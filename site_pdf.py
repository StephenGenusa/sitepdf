"""Capture a documentation site into an archive and print it to one PDF."""
import argparse
import json
import os
import hashlib
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import sitepdf
from sitepdf import sidecar, warcread
from sitepdf.archive import (ArchiveLocked, SiteRow, acquire_lock, now_iso, open_archive,
                             pid_alive)
from sitepdf.assemble import assemble
from sitepdf.consent import MODES as CONSENT_MODES
from sitepdf.discover import Fetched, extract_links, sitemap_page_urls
from sitepdf.importer import ImportStats, NothingToImport, import_foreign
from sitepdf.profiles import PROFILES, Profile, detect_profile, get_profile
from sitepdf.profiles.base import CODE_WRAP_CSS, CONSENT_HIDE_CSS
from sitepdf.modes import RenderMode, output_name, parse_when, when_from_iso
from sitepdf.publish import (link_aliases, prune_cache, render_pages, select_pages,
                             settings_hash)
from sitepdf.sidebar import count_links, prune_to_scope
from sitepdf.split import MODES as SPLIT_MODES
from sitepdf.split import part_path, period, split_entries
from sitepdf.volumes import write_volumes
from sitepdf.render import pause_between
from sitepdf.sync import SyncSettings, note_redirect, run_sync
from sitepdf.urllist import list_outline, read_url_list
from sitepdf.warcread import ListedPage
from sitepdf.urls import (Scope, bare_host, default_scope_prefix, looks_like_a_file,
                          normalize_scope_prefix, normalize_url, try_normalize)

COMMANDS = ("sync", "render", "purge", "export", "import")


class ScopeMismatch(Exception):
    pass


def _regex(value: str) -> str:
    try:
        re.compile(value)
    except re.error as exc:
        raise argparse.ArgumentTypeError(f"invalid regex {value!r}: {exc}")
    return value


def _zoom(value: str) -> float:
    z = float(value)
    if not 0.1 <= z <= 2.0:
        raise argparse.ArgumentTypeError("zoom must be between 0.1 and 2.0")
    return z


def _workers(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("workers must be at least 1")
    return n


def _volume_size(value: str) -> int:
    size = int(value)
    if size < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return size


def _as_of(value: str):
    try:
        return parse_when(value, end_of_day=True)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not YYYY-MM-DD or an ISO 8601 time")


def _since(value: str):
    if value.strip().lower() == "last":
        return "last"
    try:
        return parse_when(value, end_of_day=False)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not YYYY-MM-DD, an ISO 8601 time, or 'last'")


def parse_args(argv=None) -> argparse.Namespace:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv.pop(0) if argv and argv[0] in COMMANDS else "run"
    parser = argparse.ArgumentParser(
        description="Capture a documentation site into an archive and print it "
                    "to one bookmarked PDF. Commands: sync (download only), "
                    "render (print only, no network); default does both. "
                    "'collect FILE' joins several sources listed in a TOML file; "
                    "'make-list FILE' builds a .txt page list from the links on the "
                    "pages a TOML recipe names; "
                    "'topic PHRASE --zim FILE' prints the articles on a topic from a "
                    "Wikipedia ZIM file, offline; "
                    "'purge' deletes archived pages the site's rules now exclude; "
                    "'export' writes the archive as a .wacz file for other tools; "
                    "'import' reads a .wacz, .warc, .warc.gz or .zim file into a new "
                    "archive. Naming such a file in place of a URL imports it "
                    "and prints it, and 'export' of one writes it as a .wacz.")
    parser.add_argument("--version", action="version",
                        version=f"sitepdf {sitepdf.__version__}")
    parser.add_argument("url", help="starting page, e.g. https://vllm-sr.ai/docs/intro, "
                                    "or a .txt file listing pages to print in order, "
                                    "or a .wacz, .warc, .warc.gz or .zim file to print")
    parser.add_argument("--zoom", type=_zoom, default=1.0,
                        help="print scale factor, 0.1 to 2.0 (default 1.0)")
    parser.add_argument("--delay", type=float, default=3.0,
                        help="base seconds to wait after a page that loaded in "
                             "full (default 3.0)")
    parser.add_argument("--check-delay", type=float, default=0.5,
                        help="base seconds to wait after a page that had not "
                             "changed (default 0.5)")
    parser.add_argument("--jitter", type=float, default=0.5,
                        help="random +/- fraction of each wait (default 0.5)")
    parser.add_argument("--margin", default="0.5in",
                        help="page margin as a CSS length, e.g. 0.5in or 12mm "
                             "(default 0.5in)")
    parser.add_argument("--output", default=None,
                        help="final merged PDF path (default <host>.pdf, <host>-asof-<DATE>.pdf, or <host>-since-<DATE>.pdf)")
    parser.add_argument("--work-dir", default=None,
                        help="directory for printed page PDFs (default work/<host>)")
    parser.add_argument("--archive", default=None,
                        help="archive file (default archives/<host>.sqlite)")
    parser.add_argument("--limit", type=int, default=None,
                        help="stop after this many pages load in full (sync) or "
                             "print (render); for testing")
    parser.add_argument("--force", action="store_true",
                        help="sync: load every page in full; render: print every "
                             "page again")
    parser.add_argument("--only", action="append", default=[], metavar="REGEX",
                        type=_regex,
                        help="sync: visit only pages whose URL matches this; pages "
                             "already in the archive are kept as they are, without "
                             "a request; repeatable")
    parser.add_argument("--first", type=int, default=None, metavar="N",
                        help="sync of a URL list: visit only the first N listed "
                             "pages, e.g. the newest articles of a blog; the rest "
                             "are kept as they are, without a request")
    parser.add_argument("--user-agent", default="", metavar="TEXT",
                        help="sync: the User-Agent to send, e.g. a bot name with a "
                             "contact address, which Wikipedia asks programs for: "
                             "'MyBot/1.0 (me@example.org)'. It is not stored")
    parser.add_argument("--plain-headers", action="store_true",
                        help="sync: send the headers of a browser with a window. "
                             "By default the browser names itself HeadlessChrome, "
                             "and some sites, e.g. Wikipedia, then refuse it")
    parts = parser.add_mutually_exclusive_group()
    parts.add_argument("--volume-size", type=_volume_size, default=None, metavar="MB",
                       help="render: write PDFs of about this size that link to each "
                            "other (NAME-vol01-FIRST-LAST.pdf) and NAME-index.pdf; "
                            "keep them in one folder")
    parts.add_argument("--split", choices=SPLIT_MODES, default=None,
                        help="render: write one PDF per year the pages were "
                             "published (NAME-2026.pdf), or per half year "
                             "(NAME-2026-01-to-2026-06.pdf, NAME-2026-07-to-2026-12.pdf), "
                             "instead of a single PDF; for a large blog")
    parser.add_argument("--pages", default=None, metavar="FILE",
                        help="import: a .txt page list that says which responses are "
                             "pages, their order and groups")
    parser.add_argument("--latest", action="store_true",
                        help="export: only the newest version of each current page, "
                             "with its files, instead of the whole history")
    parser.add_argument("--missing", action="store_true",
                        help="sync: visit only pages that are not in the archive "
                             "yet, e.g. to go on with an unfinished list; pages "
                             "already stored are kept as they are, without a request")
    parser.add_argument("--reload", action="append", default=[], metavar="REGEX",
                        type=_regex,
                        help="sync: visit only the archived pages whose URL "
                             "matches this and load them in full, e.g. to fetch "
                             "a file that was left out; no other page is "
                             "visited; repeatable")
    parser.add_argument("--scope", default=None,
                        help="path prefix to capture (default: the folder of the "
                             "start page, or the start URL itself when it is a "
                             "folder with pages under it)")
    parser.add_argument("--include", action="append", default=[], metavar="REGEX",
                        type=_regex,
                        help="capture only URLs matching at least one of these; "
                             "repeatable")
    parser.add_argument("--exclude", action="append", default=[], metavar="REGEX",
                        type=_regex, help="skip URLs matching this; repeatable")
    parser.add_argument("--profile", choices=sorted(PROFILES), default=None,
                        help="site profile (default: detected from the page)")
    parser.add_argument("--max-pages", type=int, default=2000,
                        help="stop after visiting this many pages (default 2000)")
    parser.add_argument("--max-failures-in-a-row", type=int, default=20, metavar="N",
                        help="stop the sync when N pages in a row fail to load, "
                             "e.g. when the site starts refusing requests; "
                             "0 never stops (default 20)")
    parser.add_argument("--max-asset-size", type=float, default=125.0,
                        help="largest file to store, in MB (default 125)")
    parser.add_argument("--asset-max-age", type=float, default=7.0,
                        help="reuse a stored file confirmed within this many "
                             "days instead of downloading it (default 7)")
    parser.add_argument("--allow-mass-delete", action="store_true",
                        help="mark pages deleted even when more than half the "
                             "site looks gone")
    parser.add_argument("--hide-css", default="",
                        help="extra CSS added to every page before printing; sync "
                             "saves it with the site, so later runs reuse it")
    parser.add_argument("--consent", choices=CONSENT_MODES, default="reject",
                        help="cookie notices when printing: reject (press reject, "
                             "else OK, else accept), accept, hide (no clicks), or "
                             "off (default reject)")
    parser.add_argument("--max-image-width", type=int, default=2000, metavar="PIXELS",
                        help="render: print pictures wider than this many pixels at "
                             "this width, as JPEG, so a page with many large pictures "
                             "still prints; 0 prints them as they are. The archive "
                             "keeps the originals. Pages printed before are reused; "
                             "--force prints them again (default 2000)")
    parser.add_argument("--dry-run", action="store_true",
                        help="purge: list the pages that would be deleted, delete nothing")
    parser.add_argument("--verbose", action="store_true",
                        help="list files that were not in the archive when printing, "
                             "and links to site pages the PDF lacks")
    parser.add_argument("--workers", type=_workers, default=4,
                        help="pages printed at the same time (default 4)")
    parser.add_argument("--include-deleted", action="store_true",
                        help="also print deleted pages, in a Deleted pages section")
    when = parser.add_mutually_exclusive_group()
    when.add_argument("--as-of", type=_as_of, default=None, metavar="DATE",
                      help="print the site as it was on DATE (YYYY-MM-DD or an "
                           "ISO 8601 time; UTC unless the time has a zone)")
    when.add_argument("--since", type=_since, default=None, metavar="DATE",
                      help="print only pages added or changed since DATE, or "
                           "'last' for since the previous PDF")
    args = parser.parse_args(argv)
    args.command = command
    return args


def _archive_covers(path: Path, url: str) -> bool:
    """Whether the archive at path captures a scope that includes url."""
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            row = db.execute("SELECT host, scope_prefix FROM site WHERE id=1").fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return False
    key = try_normalize(url)
    return row is not None and key is not None and Scope(row[0], row[1]).allows(key)


def default_name(url: str, archives: Path = Path("archives"),
                 scope: str | None = None) -> str:
    """<host>, or <host>-<docs folder> so doc sets on one host get separate files.

    The folder is the given scope, else the start page's folder. An existing
    <host>.sqlite that already captures this URL keeps its name.
    """
    host = bare_host(urlsplit(url).netloc)
    if _archive_covers(archives / f"{host}.sqlite", url):
        return host
    prefix = normalize_scope_prefix(scope) if scope else default_scope_prefix(url)
    folder = prefix.strip("/").replace("/", "-")
    return f"{host}-{folder}" if folder else host


def apply_url_list(args) -> None:
    """When the url argument is a .txt list of pages, set the start page, rules and names.

    The list's file name names the archive, e.g. reading.txt gives
    archives/reading.sqlite and reading.pdf. Raises ValueError for a bad list.
    """
    args.url_list = None
    args.url_outline = None
    if not args.url.lower().endswith(".txt"):
        return
    path = Path(args.url)
    if not path.is_file():
        raise ValueError(f"{path} does not exist")
    args.url_list = read_url_list(path)
    args.url_outline = list_outline(path)
    args.url = args.url_list[0][0]
    # the whole site is in scope, so a listed page that names another page as
    # canonical (e.g. a wiki redirect title) can give way to it; the sync
    # follows no links, so nothing else is visited
    args.scope = "/"
    args.include = []
    if not args.archive:
        args.archive = str(Path("archives") / f"{path.stem}.sqlite")


def apply_archive_file(args) -> None:
    """When the url argument is a .wacz, .warc or .zim file, note it and name the archive after it.

    talks.warc.gz gives archives/talks.sqlite and talks.pdf. Raises ValueError
    when the file does not exist.
    """
    args.source = None
    if not warcread.is_archive_file(args.url):
        return
    path = Path(args.url)
    if not path.is_file():
        raise ValueError(f"{path} does not exist")
    args.source = path
    if not args.archive:
        args.archive = str(Path("archives") / f"{warcread.stem(path)}.sqlite")


def _file_facts(source: Path) -> dict:
    stat = source.stat()
    return {"size": stat.st_size, "mtime": int(stat.st_mtime)}


def import_state(archive_path: Path, source: Path, extra: dict | None = None) -> str:
    """none: no archive yet; same: it was imported from this file as it is now; else changed.

    extra holds more facts the import recorded that must also still hold.
    """
    if not archive_path.exists():
        return "none"
    try:
        db = sqlite3.connect(archive_path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            row = db.execute("SELECT info_json FROM run WHERE kind='import'"
                             " ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            db.close()
        info = json.loads(row[0]) if row and row[0] else {}
    except (sqlite3.Error, ValueError):
        return "changed"
    facts = {**_file_facts(source), **(extra or {})}
    return "same" if all(info.get(k) == v for k, v in facts.items()) else "changed"


def _pages_sha(args) -> str | None:
    """What identifies the --pages list an import was given; None without one."""
    if not getattr(args, "pages", None):
        return None
    try:
        return hashlib.sha256(Path(args.pages).read_bytes()).hexdigest()
    except OSError:
        return None


def _remove_building(building: Path) -> None:
    """Delete an unfinished import: the database and the files SQLite and the lock keep by it."""
    for suffix in ("", "-wal", "-shm", ".lock"):
        building.with_name(building.name + suffix).unlink(missing_ok=True)


def _say_imported(source: Path, pages: int, versions: int, files: int,
                  stats: ImportStats | None) -> None:
    print(f"Imported {source.name}: {pages} pages ({versions} versions), {files} files")
    if stats is None:
        return
    read = stats.read
    skipped = read.non_get + read.partial + read.not_http
    for count, text in (
            (stats.skipped_files, "files were larger than --max-asset-size and were not stored"),
            (len(stats.listed_missing), "listed pages are not in the file"),
            (len(stats.not_html), "listed pages are not HTML"),
            (skipped, f"responses were skipped ({read.non_get} not GET, {read.partial} partial,"
                      f" {read.not_http} not http)"),
            (read.not_modified, "\"not modified\" answers (304) hold no file and were left out"),
            (read.unresolved_revisits,
             "revisit records point at a response the file does not hold")):
        if count:
            print(f"  {count} {text}")


def build_archive(archive_path: Path, fill, info, label: str):
    """Build a new archive at archive_path; nothing is left when it fails.

    fill(archive) puts the content in and returns (counts, stats), where
    counts has pages, versions and files. info(stats) gives what the import
    run records. label names what was read, for messages. Returns (exit
    code, counts, stats).
    """
    from sitepdf.zimcrawl import BadZim  # this module does not load libzim

    building = archive_path.with_name(archive_path.name + ".importing")
    made_folder = not archive_path.parent.exists()
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    lock = building.with_name(building.name + ".lock")
    try:
        # a leftover of a failed import is cleared; one being written is left alone
        acquire_lock(lock, pid_alive)
    except ArchiveLocked as exc:
        print(exc)
        return 2, None, None
    _remove_building(building)
    try:
        with open_archive(building) as archive:
            counts, stats = fill(archive)
            now = now_iso()
            with archive.db:
                archive.add_run("import", started_at=now, finished_at=now, status="done",
                                stats=counts, info=info(stats))
            archive.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for suffix in ("-wal", "-shm", ".lock"):
            building.with_name(building.name + suffix).unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            # an archive being replaced: its side files must not meet the new one
            archive_path.with_name(archive_path.name + suffix).unlink(missing_ok=True)
        os.replace(building, archive_path)
    except BaseException as exc:
        _remove_building(building)
        if made_folder and archive_path.parent.exists() and not any(archive_path.parent.iterdir()):
            archive_path.parent.rmdir()
        if isinstance(exc, NothingToImport):
            print(f"{label} holds no HTML pages to import.")
            return 2, None, None
        if isinstance(exc, (warcread.BadArchiveFile, sidecar.UnknownFormat, BadZim)):
            print(exc)
            return 2, None, None
        raise
    return 0, counts, stats


def do_import(args, archive_path: Path) -> int:
    """Read args.source into a new archive at archive_path; nothing is left when it fails."""
    source = args.source
    listed = outline = None
    if args.pages:
        try:
            listed = [ListedPage(url, title or None, None)
                      for url, title in read_url_list(Path(args.pages))]
            outline = list_outline(Path(args.pages))
        except (ValueError, OSError) as exc:
            print(exc)
            return 2
    max_size = int(args.max_asset_size * 1024 * 1024)
    if source.name.lower().endswith(".zim"):
        return _import_zim(args, archive_path, listed, outline, max_size)

    def fill(archive):
        if warcread.has_sidecar(source):
            return sidecar.restore(archive, source, max_size=max_size), None
        stats = import_foreign(
            archive, source,
            # a WACZ whose page list is empty says nothing about pages
            listed=listed if listed is not None
            else (warcread.listed_pages(source) or None),
            outline=outline, scope=args.scope, includes=args.include,
            excludes=args.exclude, profile=args.profile, max_size=max_size)
        return {"pages": stats.pages, "versions": stats.versions, "files": stats.files}, stats

    code, counts, stats = build_archive(
        archive_path, fill,
        lambda stats: {"file": source.name, **_file_facts(source),
                       "foreign": stats is not None, "pages_sha256": _pages_sha(args)},
        source.name)
    if code == 0:
        _say_imported(source, counts["pages"], counts["versions"], counts["files"], stats)
    return code


def _import_zim(args, archive_path: Path, listed, outline, max_size: int) -> int:
    """Read the ZIM file args.source into a new archive: all of it, or the --pages list."""
    from sitepdf.importer import import_records
    from sitepdf.zimread import (BadZim, ZimStats, count_pages, open_zim, records,
                                 whole_pages, whole_records)

    source = args.source
    try:
        with open_zim(source) as zim:
            if listed is None and zim.entry_count > args.max_pages \
                    and count_pages(zim, args.max_pages) > args.max_pages:
                print(f"{source} has more than {args.max_pages:,} pages, so it was not "
                      "imported.")
                if zim.kind == "wiki":
                    print(f'  For a topic from a large ZIM:   python site_pdf.py topic '
                          f'"PHRASE" --zim {source}')
                    print(f"  For chosen pages:               python site_pdf.py {source} "
                          "--pages LIST.txt")
                print(f"  To import it all:               python site_pdf.py {source} "
                      "--max-pages N")
                if zim.kind == "crawl":
                    print(f"  To print only chosen pages:     python site_pdf.py {source} "
                          "--pages LIST.txt")
                    print("    (every file in the ZIM is still copied into the archive)")
                return 2
            if zim.kind == "crawl" and (zim.main is None or "/" not in zim.main):
                raise BadZim(f"{source} has no start page, so its site cannot be told "
                             "from the other sites it holds files from.")
            if not zim.known_scraper:
                print(f"{source.name} was made by {zim.scraper or 'an unnamed scraper'}, "
                      "which is untested here; it is read as a wiki.")
            zim_stats = ZimStats()
            if listed is not None and zim.kind == "wiki":
                # a wiki can be huge: take the listed pages and what they need, not all of it
                where = _list_base(zim, [page.url for page in listed])
                if where is None:
                    print(f"None of the pages in {args.pages} are in {source.name}.")
                    return 2
                paths = [path for path in (where.path(page.url) for page in listed)
                         if path is not None and zim.has(path)]

                def read(remember):
                    return records(zim, where, paths, max_size=max_size, stats=zim_stats,
                                   remember=remember)
            else:
                def read(remember):
                    return whole_records(zim, max_size=max_size, stats=zim_stats,
                                         remember=remember)

            pages = listed if listed is not None else whole_pages(zim, max_size)

            def fill(archive):
                stats = import_records(
                    archive, read, name=source.name, listed=pages, outline=outline,
                    scope=args.scope, includes=args.include, excludes=args.exclude,
                    profile=args.profile)
                return {"pages": stats.pages, "versions": stats.versions,
                        "files": stats.files}, stats

            info = {"file": source.name, **_file_facts(source), "foreign": True,
                    "pages_sha256": _pages_sha(args),
                    "zim": {"name": zim.name, "scraper": zim.scraper, "date": zim.date}}
            code, counts, stats = build_archive(archive_path, fill, lambda _: info,
                                                source.name)
    except BadZim as exc:
        print(exc)
        return 2
    if code == 0:
        _say_imported(source, counts["pages"], counts["versions"], counts["files"], stats)
        _say_left_out(len(zim_stats.missing), len(zim_stats.too_large),
                      zim_stats.missing + zim_stats.too_large, args.verbose)
    return code


def resolve_paths(args) -> tuple[Path | None, Path, Path]:
    """Output, work folder, and archive paths; also sets args.name for file names."""
    args.name = (Path(args.archive).stem if args.archive
                 else default_name(args.url, scope=args.scope))
    output = Path(args.output) if args.output else None
    work_dir = Path(args.work_dir) if args.work_dir else Path("work") / args.name
    archive = (Path(args.archive) if args.archive
               else Path("archives") / f"{args.name}.sqlite")
    return output, work_dir, archive


def apply_stored_settings(args, row: SiteRow | None) -> None:
    """Fill settings the command did not give from the archive's site row."""
    if row is None:
        return
    if args.scope is not None and normalize_scope_prefix(args.scope) != row.scope_prefix:
        raise ScopeMismatch(
            f"This archive captures scope {row.scope_prefix}, not "
            f"{normalize_scope_prefix(args.scope)}. Use --archive with another "
            "file to capture a different part of the site.")
    if args.scope is None:
        stored = Scope(host=row.host, prefix=row.scope_prefix)
        url = try_normalize(args.url)
        if url is None or not stored.allows(url):
            raise ScopeMismatch(
                f"This archive captures scope {row.scope_prefix}, and {args.url} "
                "is outside it. Use --archive with another file to capture a "
                "different part of the site, or pass --scope.")
        args.scope = row.scope_prefix
    if not args.include and not getattr(args, "url_list", None):
        args.include = list(row.includes)
    if not args.exclude:
        args.exclude = list(row.excludes)
    if args.profile is None:
        args.profile = row.profile
    if not args.hide_css:
        args.hide_css = row.hide_css


@dataclass
class Site:
    start_url: str
    profile: Profile
    scope: Scope


def _default_prefix(start: Fetched) -> str:
    """Folder of the start page, or the start URL itself when pages live under it.

    Servers add or drop trailing slashes, so the URL alone cannot tell a folder
    from a page. The links on the start page can.
    """
    parts = urlsplit(start.url)
    path = parts.path or "/"
    folder = path if path.endswith("/") else path + "/"
    parent = default_scope_prefix(
        urlunsplit(parts._replace(path=path.rstrip("/"), query="", fragment="")))
    host = bare_host(parts.netloc)
    for link in extract_links(start.text, start.url):
        link_parts = urlsplit(link)
        if bare_host(link_parts.netloc) != host:
            continue
        link_path = (link_parts.path.rstrip("/") + "/")
        if link_path.startswith(folder) and len(link_path) > len(folder):
            return folder
    return parent


def resolve_site(args, start: Fetched) -> Site:
    """Build the site from the start page as fetched, after any redirects."""
    profile = get_profile(args.profile) if args.profile else detect_profile(start.text)
    prefix = (normalize_scope_prefix(args.scope) if args.scope
              else _default_prefix(start))
    excludes = tuple(args.exclude) + tuple(
        profile.default_excludes(start.url, start.text, prefix))
    # a page the list names is a page, even when its address ends like a file
    listed = frozenset(filter(None, (try_normalize(row[0])
                                     for row in getattr(args, "url_list", None) or [])))
    scope = Scope(host=urlsplit(start.url).netloc, prefix=prefix,
                  includes=tuple(args.include), excludes=excludes, pages=listed)
    return Site(start_url=normalize_url(start.url), profile=profile, scope=scope)


def run_info(args, browser_version: str) -> dict:
    """What made a run, for the archive. The text of --user-agent is never kept."""
    return {"tool": f"sitepdf {sitepdf.__version__}",
            "browser": f"Chromium {browser_version}",
            "plain_headers": bool(args.plain_headers),
            "custom_user_agent": bool(args.user_agent)}


def do_reload(args, archive) -> int:
    """Load again only the archived pages that match --reload."""
    from sitepdf.capture import capture_session
    from sitepdf.sync import reload_pages
    from sitepdf.watchdog import Watchdog

    row = archive.get_site()
    if row is None:
        print("--reload needs an archive that has been synced before.")
        return 2
    profile = get_profile(args.profile or row.profile)
    patterns = [re.compile(p) for p in args.reload]
    with capture_session(archive, max_age_days=args.asset_max_age,
                         max_size_mb=args.max_asset_size,
                         plain_headers=args.plain_headers,
                         user_agent=args.user_agent) as cap, Watchdog() as dog:
        stats = reload_pages(
            archive, matches=lambda url: any(p.search(url) for p in patterns),
            visit=lambda fetch_url, stored: cap.visit(fetch_url, stored, profile=profile,
                                                      full=True),
            settings=SyncSettings(delay=args.delay, jitter=args.jitter,
                                  max_failures_in_a_row=args.max_failures_in_a_row),
            watchdog=dog, info=run_info(args, getattr(cap, "browser_version", "")))
    if not stats.visited:
        print("No archived page matches --reload; nothing was visited.")
        return 2
    print(f"Reloaded {stats.loaded} of {stats.visited} pages: "
          f"{stats.new_versions} new versions, {stats.errors} errors")
    print(f"Files: {stats.files_downloaded} downloaded, "
          f"{stats.files_reused} reused from the archive, "
          f"{stats.files_failed} failed")
    if stats.stopped_by_failures:
        print(f"Stopped early: {stats.stopped_by_failures} pages in a row failed "
              "to load. Nothing was printed; run the same command again later.")
        return 2
    return 1 if stats.errors else 0


def only_rule(args, archive):
    """The pages --only, --first and --missing let a sync visit; None when none is given."""
    if not args.only and args.first is None and not args.missing:
        return None
    patterns = [re.compile(p) for p in args.only]
    listed = getattr(args, "url_list", None) or []
    first = {try_normalize(row[0]) for row in listed[:args.first or 0]}

    # a listed address can be another address of a stored page (a redirect
    # title, or the same title spelled with %27); that page is stored too
    aliases = archive.aliases() if args.missing else {}

    def not_stored(url: str) -> bool:
        for _ in range(5):
            page = archive.get_page(url)
            if page is not None and archive.newest_version(page.id) is not None:
                return False
            if url not in aliases:
                return True
            url = aliases[url]
        return True

    return lambda url: (url in first or any(p.search(url) for p in patterns)
                        or (args.missing and not_stored(url)))


# The start page is the first request of a run, so a server that is already
# limiting us refuses it before the sync's own slow-down rules apply. Wait and
# try again a few times, each wait at least this long, in seconds.
START_WAITS = (30.0, 60.0, 120.0, 240.0)


def start_wait(start, attempt: int) -> float | None:
    """Seconds to wait before loading the start page again; None to stop trying.

    Only a 429, or a refusal that names a wait (Retry-After), is tried again.
    The wait is what the server asked for when that is longer, at most 10 minutes.
    """
    if start.outcome != "error" or attempt >= len(START_WAITS):
        return None
    if start.retry_after is None and start.error != "HTTP 429":
        return None
    return min(600.0, max(START_WAITS[attempt], start.retry_after or 0.0))


def visit_start(cap, archive, args):
    """Load the start page in full, following redirects, and read its sidebar.

    Starts from the stored page's fetch URL when there is one, so an unchanged
    start page costs one request instead of a redirect plus a load. A URL list
    is its own outline, so its start page skips the sidebar and the profile's
    page list, e.g. MediaWiki's API request for every article.
    """
    profile = get_profile(args.profile) if args.profile else None
    stored = archive.get_page(try_normalize(args.url) or args.url)
    url = stored.fetch_url if stored is not None and stored.fetch_url else args.url
    result = None
    for _ in range(6):
        result = cap.visit(url, stored, profile=profile, choose_profile=detect_profile,
                           full=True, read_sidebar=not getattr(args, 'url_list', None))
        note_redirect(archive, result)
        if result.outcome != "redirect" or not result.redirect_to:
            return result
        url = result.redirect_to
        stored = archive.get_page(try_normalize(url) or url)
    return result


def read_sidebar(site: Site, start):
    """Parse the sidebar; relative links resolve against the URL the page loaded from."""
    return site.profile.parse_sidebar(start.sidebar_html or "", start.requested_url)


def do_sync(args, archive) -> int:
    from sitepdf.capture import capture_session, looks_like_bot_check
    from sitepdf.watchdog import Watchdog

    if args.reload:
        return do_reload(args, archive)
    if args.first is not None and not args.url_list:
        print("--first needs a URL list file.")
        return 2
    apply_stored_settings(args, archive.get_site())
    with capture_session(archive, max_age_days=args.asset_max_age,
                         max_size_mb=args.max_asset_size,
                         plain_headers=args.plain_headers,
                         user_agent=args.user_agent) as cap, Watchdog() as dog:
        for attempt in range(len(START_WAITS) + 1):
            with dog.guard(args.url):
                start = visit_start(cap, archive, args)
                if looks_like_bot_check(start):
                    # let the check's script set its cookie, then load the real page
                    print("  the start page looks like a bot check; letting it finish")
                    cap.warm_up(args.url)
                    start = visit_start(cap, archive, args)
            wait = start_wait(start, attempt)
            if wait is None:
                break
            print(f"  {args.url}: the server asked us to slow down; "
                  f"waiting {wait:.0f} s, then trying again")
            pause_between(wait, 0.0)
        if start.outcome != "loaded":
            print(f"Could not load {args.url}: {start.error or start.outcome}")
            return 2
        fetched = Fetched(start.requested_url, 200, "text/html",
                          start.server_html.decode("utf-8", "replace"))
        site = resolve_site(args, fetched)
        archive.save_site(SiteRow(start_url=site.start_url,
                                  host=bare_host(site.scope.host),
                                  scope_prefix=site.scope.prefix,
                                  includes=list(args.include),
                                  excludes=list(args.exclude),
                                  profile=site.profile.name,
                                  hide_css=args.hide_css))
        if args.url_list:
            # the list is the outline, in its order; no sidebar, sitemap or links
            print(f"Syncing {len(args.url_list)} listed pages "
                  f"(profile {site.profile.name})")
            sidebar = args.url_outline
            sitemap_urls = []
        else:
            print(f"Syncing {site.start_url} "
                  f"(profile {site.profile.name}, scope {site.scope.prefix})")
            full_sidebar = read_sidebar(site, start)
            sidebar = prune_to_scope(full_sidebar, site.scope.allows)
            kept, total = count_links(sidebar), count_links(full_sidebar)
            print(f"  sidebar links: {kept}")
            if total >= 5 and kept < total / 2:
                print(f"  warning: scope {site.scope.prefix} keeps only {kept} of "
                      f"{total} sidebar links; pass --scope to widen it")
            sitemap_urls = []
            for url in sitemap_page_urls(start.requested_url,
                                         scope_prefix=site.scope.prefix):
                norm = try_normalize(url)
                if norm is not None and site.scope.allows(norm):
                    sitemap_urls.append(url)
            print(f"  sitemap urls in scope: {len(sitemap_urls)}")

        settings = SyncSettings(delay=args.delay, jitter=args.jitter,
                                check_delay=args.check_delay,
                                max_pages=args.max_pages, limit=args.limit,
                                allow_mass_delete=args.allow_mass_delete,
                                follow_links=not args.url_list,
                                only=only_rule(args, archive),
                                max_failures_in_a_row=args.max_failures_in_a_row)

        def visit(fetch_url, stored):
            return cap.visit(fetch_url, stored, profile=site.profile, full=args.force)

        stats = run_sync(archive, start_url=site.start_url, scope=site.scope,
                         start=start, sidebar=sidebar, sitemap_urls=sitemap_urls,
                         visit=visit, settings=settings, progress=True,
                         watchdog=dog,
                         info=run_info(args, getattr(cap, "browser_version", "")))

    print(f"Visited {stats.visited} pages: {stats.loaded} loaded, "
          f"{stats.unchanged} unchanged, {stats.new_versions} new versions, "
          f"{stats.unlisted} unlisted, {stats.deleted} deleted, "
          f"{stats.errors} errors")
    print(f"Files: {stats.files_downloaded} downloaded, "
          f"{stats.files_reused} reused from the archive, "
          f"{stats.files_failed} failed")
    if stats.visited >= args.max_pages:
        print(f"  warning: stopped at --max-pages {args.max_pages}; "
              "some pages were not visited")
    if stats.stopped_by_failures:
        print(f"Stopped early: {stats.stopped_by_failures} pages in a row failed "
              "to load, so the site may be refusing requests. Nothing was "
              "printed. Run the same command again later to continue "
              "(--max-failures-in-a-row 0 turns this check off).")
        return 2  # a run that does not print: the PDF would miss most pages
    if stats.deletions_blocked:
        print(f"warning: {stats.deletions_blocked} pages look deleted, more than "
              "half of the site; no pages were marked deleted. Pass "
              "--allow-mass-delete if this is real.")
    if stats.error_urls:
        print("Pages that failed (re-run to retry):")
        for url in stats.error_urls:
            print(f"  {url}")
        return 1
    return 0


def render_mode(args, archive) -> RenderMode | None:
    """The mode for this render; None when --since last has nothing to compare with."""
    since = args.since
    if since == "last":
        previous = archive.last_live_render()
        if previous is None:
            return None
        since = when_from_iso(archive.run_started(previous))
    return RenderMode(include_deleted=args.include_deleted, as_of=args.as_of,
                      since=since)


def site_scope(archive, row, profile) -> Scope:
    """The site's rules as saved, plus the profile's default excludes."""
    start = archive.get_page(row.start_url)
    newest = archive.newest_version(start.id) if start is not None else None
    html = archive.version_html(newest) if newest is not None else ""
    excludes = list(row.excludes) + profile.default_excludes(row.start_url, html,
                                                             row.scope_prefix)
    # a page the archive holds is a page, even when its address ends like a file
    stored = frozenset(p.url for p in archive.pages_with_status("current", "unlisted", "deleted")
                       if looks_like_a_file(urlsplit(p.url).path))
    return Scope(host=row.host, prefix=row.scope_prefix, includes=tuple(row.includes),
                 excludes=tuple(excludes), pages=stored)


def print_missing_links(missing: list[str], verbose: bool) -> None:
    """Report links to pages on the site that the PDF lacks, e.g. pages the crawl missed."""
    if not missing:
        return
    if not verbose:
        print(f"  {len(missing)} links point to pages on this site that are not in "
              "the PDF; --verbose lists them" if len(missing) > 1 else
              "  1 link points to a page on this site that is not in the PDF; "
              "--verbose lists it")
        return
    print(f"  {len(missing)} links point to pages on this site that are not in the PDF:"
          if len(missing) > 1 else
          "  1 link points to a page on this site that is not in the PDF:")
    for url in missing:
        print(f"    {url}")


def pdf_parts(args, archive, plan, output: Path):
    """(output file, entries) for each PDF to write: one, or one per period with --split."""
    if not args.split:
        return [(output, plan.entries)]

    def label(entry):
        return period(archive.version_html(plan.versions[entry.url]), args.split)

    parts = split_entries(plan.entries, label)
    return [(part_path(output, label), entries) for label, entries in parts.items()]


def do_render(args, archive, output: Path | None, work_dir: Path) -> int:
    from sitepdf.replay import replay_worker
    from sitepdf.watchdog import Watchdog

    row = archive.get_site()
    if row is None or archive.last_run("sync") is None:
        print("Nothing is archived for this site yet. Run sync first.")
        return 2
    mode = render_mode(args, archive)
    if mode is None:
        print("There is no earlier PDF to compare with. Print once without "
              "--since last first.")
        return 2
    plan = select_pages(archive, mode)
    if plan is None:
        print(f"Nothing was archived on or before {mode.as_of.label}.")
        return 2
    if not plan.versions:
        if mode.since is not None:
            print(f"No pages changed since {mode.since.label}. No PDF was written.")
        else:
            print("No pages to print. No PDF was written.")
        return 0
    output = output or Path(output_name(args.name, mode))
    profile = get_profile(row.profile)
    site_css = args.hide_css or row.hide_css  # the command's CSS, else the saved one
    parts = (profile.hide_css, CONSENT_HIDE_CSS, CODE_WRAP_CSS, site_css)
    hide_css = "\n".join(c for c in parts if c)
    key = settings_hash(args.zoom, args.margin, hide_css, args.consent,
                        args.max_image_width)
    path = archive.file_path()

    def open_worker():
        return replay_worker(path, zoom=args.zoom, margin=args.margin,
                             hide_css=hide_css, consent=args.consent,
                             content_selector=profile.content_selector,
                             max_image_width=args.max_image_width)

    run_id = archive.start_run("render")
    status = "failed"
    counts: dict = {}
    try:
        with Watchdog() as dog:
            counts = render_pages(plan.entries, plan.versions, work_dir,
                                  open_worker=open_worker, settings_key=key,
                                  workers=args.workers, force=args.force,
                                  limit=args.limit, verbose=args.verbose,
                                  progress=True, watchdog=dog)
        print(f"Printed {counts['rendered']}, reused {counts['cached']} cached, "
              f"{counts['failed']} failed, {counts['misses']} files not in the "
              "archive")
        if not any(e.status == "rendered" for e in plan.entries):
            print("No page could be printed. No PDF was written.")
            return 1
        output.parent.mkdir(parents=True, exist_ok=True)
        parts = []
        if args.volume_size:
            result = write_volumes(plan.entries, work_dir, output,
                                   args.volume_size * 1_000_000,
                                   aliases=link_aliases(archive, plan.versions),
                                   progress=True,
                                   wanted=site_scope(archive, row, profile).allows)
            for path, pages in result["files"]:
                print(f"Wrote {path}: {pages} pages")
            print(f"{result['links_rewritten']} links within volumes, "
                  f"{result['cross_links']} between volumes")
            print_missing_links(result["missing_links"], args.verbose)
        else:
            parts = pdf_parts(args, archive, plan, output)
        for part_output, entries in parts:
            result = assemble(entries, work_dir, part_output,
                              aliases=link_aliases(archive, plan.versions),
                              progress=True,
                              wanted=site_scope(archive, row, profile).allows)
            print(f"Wrote {part_output}: {result['pages']} pages, "
                  f"{result['links_rewritten']} internal links rewritten")
            print_missing_links(result["missing_links"], args.verbose)
        status = "partial" if args.limit or counts["failed"] else "done"
    finally:
        archive.finish_run(run_id, status, {
            **counts, "as_of": mode.as_of.iso if mode.as_of else None})
    # a partial or past-date PDF uses only some cached files; pruning after it
    # would make the next full render print those pages again
    if not args.limit and mode == RenderMode():
        removed = prune_cache(work_dir, {e.pdf_name for e in plan.entries
                                         if e.pdf_name})
        if removed:
            print(f"Removed {removed} old cached files")
    return 1 if counts["failed"] else 0


def do_collect(argv: list[str], run=None) -> int:
    """Sync and print each source of a collection file, then join them by section.

    Options other than --render-only are passed to every source, e.g. --delay.
    """
    from sitepdf.collection import (expand_sources, load_collection, merge_parts,
                                    source_argv)

    parser = argparse.ArgumentParser(
        prog="site_pdf.py collect",
        description="Capture several doc sources into one PDF, grouped by section.")
    parser.add_argument("file", help="collection file (TOML)")
    parser.add_argument("--render-only", action="store_true",
                        help="print from the archives without syncing")
    args, common = parser.parse_known_args(argv)
    run = run or main
    try:
        collection = load_collection(Path(args.file))
    except (OSError, ValueError) as exc:
        print(exc)
        return 2
    parts, failed = [], 0
    for section in collection.sections:
        if section.sources_from is not None:
            try:
                found = expand_sources(section.sources_from)
            except ValueError as exc:
                print(f"  {section.title}: {exc}")
                failed += 1
                found = []
            print(f"{section.title}: {len(found)} sources from {section.sources_from.page}")
            # listed sources first: a version in development is not on the page
            section.sources = section.sources + found
    for i, section in enumerate(collection.sections, 1):
        for j, source in enumerate(section.sources, 1):
            part = Path("work") / collection.name / "parts" / f"{i:02d}-{j:02d}.pdf"
            print(f"== {section.title} / {source.title}")

            def run_step(command) -> int:
                # one source's failure must not end the whole collection
                try:
                    return run(source_argv(command, source, collection.name, part, common))
                except Exception as exc:
                    print(f"  {command} failed for {source.url}: {exc}")
                    return 2

            if not args.render_only and run_step("sync") == 2:
                print(f"  skipped: {source.url} could not be synced")
                failed += 1
                continue
            if run_step("render") != 0:
                failed += 1
            parts.append((section.title, source.title, part))
    pages = merge_parts(parts, Path(collection.output), progress=True)
    if pages:
        print(f"Wrote {collection.output}: {pages} pages from {len(parts)} sources")
    else:
        print("No source could be printed. No PDF was written.")
    return 1 if failed or not pages else 0


def do_make_list(argv: list[str]) -> int:
    """Build a URL list from the source pages a recipe names."""
    import sitepdf.listmaker as listmaker

    parser = argparse.ArgumentParser(prog="site_pdf.py make-list",
                                     description="build a URL list from a recipe of source pages")
    parser.add_argument("recipe", help="a .toml recipe, e.g. lists/wikipedia-cs.toml")
    parser.add_argument("--delay", type=float, default=3.0,
                        help="base seconds between source pages (default 3)")
    parser.add_argument("--jitter", type=float, default=0.5,
                        help="random +/- fraction of each wait (default 0.5)")
    parser.add_argument("--plain-headers", action="store_true",
                        help="send the headers of a browser with a window, for "
                             "sites that refuse a headless one, e.g. Wikipedia")
    parser.add_argument("--new", action="store_true",
                        help="keep the list and add only the links it lacks, on top of "
                             "their group; stop at the first source page with no new "
                             "link. For sources that show the newest pages first")
    args = parser.parse_args(argv)
    try:
        report = listmaker.make_list(
            Path(args.recipe), new_only=args.new,
            fetch=lambda urls: listmaker.fetch_pages(
                urls, args.delay, args.jitter,
                **({"plain_headers": True} if args.plain_headers else {})))
    except (OSError, ValueError) as exc:
        print(exc)
        return 2
    for page, count in report.counts:
        print(f"  {count} pages from {page}")
    if report.pool:
        print(f"  {report.pool} more pages from the pool")
    if args.new:
        print(f"Added {report.added} new pages to {report.output} ({report.written} in all).")
        if report.added:
            print("Capture only those with:")
            print(f"  python site_pdf.py {report.output} --first {report.added}")
        return 0
    print(f"Wrote {report.output}: {report.written} pages. Check or edit it, then run:")
    print(f"  python site_pdf.py {report.output}")
    return 0


def _at_least_one(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("--max must be 1 or more")
    return number


def _list_base(zim, urls: list[str]):
    """Where the ZIM's entries live, worked out from a list's addresses; None if none fit."""
    from urllib.parse import unquote

    from sitepdf.zimread import Addresses, canonical_base

    for url in urls:
        parts = urlsplit(url)
        pieces = parts.path.lstrip("/").split("/")
        for cut in range(len(pieces)):
            path = zim.resolve(unquote("/".join(pieces[cut:])))
            if path is None:
                continue
            base = f"{parts.scheme}://{parts.netloc}/" + "".join(f"{p}/" for p in pieces[:cut])
            known = canonical_base(zim.text(path), path)
            if known == base or (known is None and zim.source
                                 and base == f"https://{zim.source}/"):
                return Addresses(base)
    return None


def _say_left_out(missing: int, too_large: int, names: list[str], verbose: bool) -> None:
    """One line for the files a ZIM's pages need that were not stored."""
    if missing or too_large:
        print(f"  {missing + too_large} files the pages need were not stored: "
              f"{missing} not in the ZIM, {too_large} larger than --max-asset-size")
        if verbose:
            for name in names:
                print(f"    {name}")


def _say_named(count: int, text: str, names: list[str], verbose: bool) -> None:
    if count:
        print(f"  {count} {text}")
        if verbose:
            for name in names:
                print(f"    {name}")


def do_topic(argv: list[str]) -> int:
    """Pick a topic's articles out of a wiki ZIM, list them, import them and print them."""
    import hashlib

    import sitepdf.topic as topics
    from sitepdf.importer import import_records
    from sitepdf.zimread import BadZim, ZimStats, find_entry, open_zim, records

    phrase = None
    if len(argv) > 1 and argv[0] == "--":      # a phrase that starts with a dash
        phrase, argv = argv[1], argv[2:]
    elif argv and not argv[0].startswith("-"):
        phrase, argv = argv[0], argv[1:]
    parser = argparse.ArgumentParser(
        prog='site_pdf.py topic "PHRASE"',
        description="Print the articles on a topic from a Wikipedia ZIM file, offline. "
                    "An article is chosen when two of three things hold: the starting "
                    "article links to it, it is in the starting article's categories, "
                    "and the ZIM's search finds it for the phrase. The printing options "
                    "of site_pdf.py (--zoom, --margin, --output, --volume-size, --split, "
                    "--workers, --verbose) also apply.")
    parser.add_argument("--zim", default=os.environ.get("SITEPDF_ZIM") or None,
                        metavar="FILE", help="the ZIM file (default: $SITEPDF_ZIM)")
    parser.add_argument("--max", type=_at_least_one, default=500, dest="limit", metavar="N",
                        help="the most articles to include (default 500)")
    parser.add_argument("--start", default=None, metavar="NAME",
                        help="the starting article (default: the best title match)")
    parser.add_argument("--category-depth", type=int, choices=(0, 1, 2), default=1,
                        help="levels of subcategory to read (default 1)")
    parser.add_argument("--list-only", action="store_true",
                        help="write the page list to lists/ and stop")
    parser.add_argument("--replace-list", action="store_true",
                        help="replace a page list that differs from this selection")
    parser.add_argument("--pages", default=None, metavar="LIST.txt",
                        help="print this page list; no phrase is given")
    own, rest = parser.parse_known_args(argv)
    if (phrase is None) == (own.pages is None):
        print('topic needs a phrase, e.g. topic "amateur radio" --zim FILE, or '
              "--pages LIST.txt to print a list, and not both. The phrase comes first, "
              "before any option.")
        return 2
    # every other option is a printing option, with its usual meaning and default
    args = parse_args(["render", "topic.txt", *rest])
    if not own.zim:
        print("topic needs a ZIM file: pass --zim FILE or set SITEPDF_ZIM.")
        return 2
    zim_path = Path(own.zim)
    if not zim_path.is_file():
        print(f"{zim_path} does not exist")
        return 2
    for name, given in (("--scope", args.scope is not None), ("--include", args.include),
                        ("--exclude", args.exclude), ("--profile", args.profile)):
        if given:
            print(f"{name} does not apply to topic: the page list says which pages are wanted.")
            return 2
    max_size = int(args.max_asset_size * 1024 * 1024)
    try:
        with open_zim(zim_path) as zim:
            if phrase is not None:
                try:
                    first = topics.start_article(zim, phrase, own.start)
                except topics.NoStart as exc:
                    print(f'No article was found to start from for "{exc}". '
                          'Name one with --start "Article name".')
                    return 2
                where = zim.addresses(first)
                print(f"Starting from: {zim.entry(first).title or first}")
                print(f"Addresses: {where.base}")
                chosen = topics.select(zim, phrase, start=first, limit=own.limit,
                                       category_depth=own.category_depth)
                print(f"Links {chosen.links:,}, in categories {chosen.in_categories:,} "
                      f"({chosen.category_pages:,} category pages), "
                      f"search hits {chosen.search_hits:,}")
                if chosen.category_limit_hit:
                    print(f"  The category walk stopped at {topics.MAX_CATEGORY_PAGES} "
                          "category pages.")
                if chosen.qualifying > own.limit:
                    print(f"{'' if chosen.exact else 'about '}{chosen.qualifying:,} articles have two or more of these; "
                          f"keeping the first {own.limit:,}")
                else:
                    print(f"{chosen.qualifying:,} articles have two or more of these, "
                          f"fewer than --max {own.limit:,}; keeping all of them")
                list_path = Path("lists") / f"{topics.slug(phrase) or 'topic'}.txt"
                text = topics.list_text(zim, where, chosen, phrase).encode("utf-8")
                if list_path.exists() and list_path.read_bytes() != text \
                        and not own.replace_list:
                    print(f"{list_path} already exists and differs from this selection.")
                    print(f"  To print it as it is:  python site_pdf.py topic "
                          f"--pages {list_path} --zim {zim_path}")
                    print("  To replace it:         add --replace-list")
                    return 2
                list_path.parent.mkdir(parents=True, exist_ok=True)
                list_path.write_bytes(text)
                print(f"Wrote {list_path}")
                if own.list_only:
                    return 0
            else:
                list_path = Path(own.pages)
            try:
                pairs = read_url_list(list_path)
                outline = list_outline(list_path)
            except (ValueError, OSError) as exc:
                print(exc)
                return 2
            if phrase is None:
                where = _list_base(zim, [url for url, _ in pairs])
                if where is None:
                    print(f"None of the pages in {list_path} are in {zim_path.name}.")
                    return 2
                print(f"Addresses: {where.base}")
            pages, listed, absent, not_pages = [], [], [], []
            for url, title in pairs:
                path = find_entry(zim, where, url)
                if path is None:
                    absent.append(url)
                    continue
                if not zim.is_html(path):
                    not_pages.append(url)
                    continue
                pages.append(path)
                # the address as the records carry it, however the list wrote it
                listed.append(ListedPage(where.address(path), title or None, None))

            def as_stored(nodes):
                for node in nodes:
                    path = find_entry(zim, where, node.url) if node.url else None
                    if path is not None:
                        node.url = where.address(path)
                    as_stored(node.children)

            as_stored(outline)
            if not pages:
                print(f"None of the pages in {list_path} are in {zim_path.name}.")
                return 2
            if not args.archive:
                args.archive = str(Path("archives") / f"{list_path.stem}.sqlite")
            output, work_dir, archive_path = resolve_paths(args)
            list_sha = hashlib.sha256(list_path.read_bytes()).hexdigest()
            state = import_state(archive_path, zim_path,
                                 {"list_sha256": list_sha, "max_asset_size": max_size})
            if state == "changed":
                # only an archive topic made is rebuilt: it can be made again from
                # the ZIM and the list, which is not true of any other archive
                try:
                    with open_archive(archive_path) as old:
                        run = old.last_run("import")
                        ours = run is not None and "list_sha256" in old.run_info(run)
                except ArchiveLocked as exc:
                    print(exc)
                    return 2
                except sqlite3.Error:
                    ours = False
                if not ours:
                    print(f"{archive_path} already exists and was not made by topic. "
                          "Delete it, or name another with --archive.")
                    return 2
            if state != "same":
                zim_stats = ZimStats()

                def fill(archive):
                    stats = import_records(
                        archive,
                        lambda remember: records(zim, where, pages, max_size=max_size,
                                                 stats=zim_stats, remember=remember),
                        name=zim_path.name, listed=listed, outline=outline)
                    return {"pages": stats.pages, "versions": stats.versions,
                            "files": stats.files}, stats

                info = {"file": zim_path.name, **_file_facts(zim_path), "foreign": True,
                        "zim": {"name": zim.name, "scraper": zim.scraper, "date": zim.date},
                        "topic": phrase, "start": where.address(pages[0]),
                        "max": own.limit if phrase is not None else None,
                        "list_sha256": list_sha, "max_asset_size": max_size}
                # the old archive stays until the new one is whole and takes its place
                code, counts, stats = build_archive(
                    archive_path, fill,
                    lambda _: {**info, "missing": len(zim_stats.missing),
                               "too_large": len(zim_stats.too_large)}, zim_path.name)
                if code != 0:
                    return code
                # pages printed from the old archive are named by its version numbers,
                # which the new archive uses again for other pages
                prune_cache(work_dir, set())
                _say_imported(zim_path, counts["pages"], counts["versions"],
                              counts["files"], stats)
                _say_named(len(absent), "listed pages are not in the ZIM", absent,
                           args.verbose)
                _say_named(len(not_pages), "listed entries are not pages and were left out",
                           not_pages, args.verbose)
                _say_left_out(len(zim_stats.missing), len(zim_stats.too_large),
                              zim_stats.missing + zim_stats.too_large, args.verbose)
    except BadZim as exc:
        print(exc)
        return 2
    try:
        with open_archive(archive_path) as archive:
            if state == "same":
                # nothing was imported this time: say again what the archive lacks
                run = archive.last_run("import")
                told = archive.run_info(run) if run is not None else {}
                _say_left_out(int(told.get("missing") or 0), int(told.get("too_large") or 0),
                              [], False)
            return do_render(args, archive, output, work_dir)
    except (ArchiveLocked, ScopeMismatch) as exc:
        print(exc)
        return 2


def do_purge(args, archive) -> int:
    """Delete archived pages that the site's current rules exclude."""
    row = archive.get_site()
    if row is None:
        print("Nothing is archived for this site yet. Run sync first.")
        return 2
    if row.origin == "import":
        print("This archive was imported from a file. purge works only on archives "
              "made by sync.")
        return 2
    profile = get_profile(row.profile)
    scope = site_scope(archive, row, profile)
    doomed = [p for p in archive.pages_with_status("current", "unlisted", "deleted")
              if not scope.allows(p.url)]
    if not doomed:
        print("Nothing to purge: every archived page is inside the site's rules.")
        return 0
    for page in doomed:
        print(f"  {page.url}")
    noun = "page" if len(doomed) == 1 else "pages"
    if args.dry_run:
        print(f"{len(doomed)} {noun} would be purged. Run again without --dry-run "
              "to delete them.")
        return 0
    archive.delete_pages([p.id for p in doomed])
    print(f"Purged {len(doomed)} {noun} and the stored content only they used.")
    return 0


def source_note(archive) -> str | None:
    """What an export says of an archive that was read from a ZIM file; else None."""
    run = archive.last_run("import")
    zim = archive.run_info(run).get("zim") if run is not None else None
    if not isinstance(zim, dict):
        return None
    note = (f"converted from ZIM {zim.get('name', '')} "
            f"({zim.get('scraper', '')}, {str(zim.get('date', ''))[:10]})")
    # the ZIM's own words go into a record header: one line, of a sensible length
    note = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", note).split())
    return note if len(note) <= 300 else note[:299] + "…"


def do_export(args, archive, output: Path | None) -> int:
    """Write the archive as a WACZ file: WARC records, an index, and our own rows."""
    import tempfile
    from datetime import datetime, timezone

    from sitepdf.wacz import write_index, write_pages, write_wacz
    from sitepdf.warcwrite import warc_date, write_warcs

    row = archive.get_site()
    if row is None or archive.last_run("sync") is None:
        print("Nothing is archived for this site yet. Run sync first.")
        return 2
    output = output or Path(f"{args.name}.wacz")
    output.parent.mkdir(parents=True, exist_ok=True)
    archive.fill_record_ids()
    chosen = sidecar.select(archive, latest=args.latest)
    if chosen.version_ids is not None and not chosen.version_ids:
        print("No current pages to export. No file was written.")
        return 0
    unfinished = output.with_name(output.name + ".tmp")
    note = source_note(archive)
    try:
        with tempfile.TemporaryDirectory(dir=output.parent, prefix=".export-") as tmp:
            work = Path(tmp)
            written = write_warcs(archive, work / "archive", chosen,
                                  software=f"sitepdf {sitepdf.__version__}", source=note)
            if not written.pages:
                print("No pages to export. No file was written.")
                return 0
            index, pages = work / "index.cdx", work / "pages.jsonl"
            write_index(written.paths, index)
            write_pages(written.pages, pages)
            extra = sidecar.write(archive, work / "sitepdf", chosen, latest=args.latest)
            # the main page is a page in the file, under the address of its record:
            # the start page's newest version when exported, else the newest page
            start = archive.get_page(row.start_url)
            newest = archive.newest_version(start.id) if start is not None else None
            wanted = newest.record_id.rsplit(":", 1)[-1] if newest is not None else None
            main_page = next((line for line in written.pages if line.id == wanted),
                             max(written.pages, key=lambda line: line.ts))
            write_wacz(unfinished, warcs=written.paths, index=index, pages=pages,
                       extra=extra, title=args.name, main_url=main_page.url,
                       main_date=main_page.ts, software=f"sitepdf {sitepdf.__version__}",
                       created=warc_date(datetime.now(timezone.utc).isoformat()),
                       source=note)
        os.replace(unfinished, output)
    finally:
        unfinished.unlink(missing_ok=True)
    versions = len(written.pages)
    files = written.responses + written.revisits - versions - written.redirects
    size = output.stat().st_size / 1_000_000
    print(f"Wrote {output}: {versions} page versions, {files} files, "
          f"{written.redirects} redirects, {size:.1f} MB")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "collect":
        return do_collect(argv[1:])
    if argv and argv[0] == "make-list":
        return do_make_list(argv[1:])
    if argv and argv[0] == "topic":
        return do_topic(argv[1:])
    args = parse_args(argv)
    try:
        apply_url_list(args)
        apply_archive_file(args)
    except ValueError as exc:
        print(exc)
        return 2
    output, work_dir, archive_path = resolve_paths(args)
    source = args.source
    if args.command == "import" and source is None:
        print("import needs a .wacz, .warc, .warc.gz or .zim file.")
        return 2
    if args.command == "sync" and source is not None:
        print(f"sync needs a URL or a .txt list; {source} is imported with: "
              f"python site_pdf.py import {source}")
        return 2
    if args.command in ("render", "purge", "export") and not archive_path.exists() \
            and not (args.command == "export" and source is not None):
        # opening the archive would create an empty file for this host
        print("Nothing is archived for this site yet. Run sync first.")
        return 2
    if source is not None and args.command in ("import", "run", "export"):
        # all of this happens before any archive is opened, so a refusal creates nothing
        state = import_state(archive_path, source)
        if state == "same" and import_state(
                archive_path, source, {"pages_sha256": _pages_sha(args)}) == "changed":
            print(f"{archive_path} was imported from {source} with a different --pages "
                  "list, or with none. Pass the same --pages list, delete the archive "
                  "to import again, or pass --archive.")
            return 2
        if args.command == "import" and state != "none":
            print(f"{archive_path} already exists. Delete it to import {source} again, "
                  "or pass --archive.")
            return 2
        if state == "changed":
            print(f"{source} has changed since it was imported into {archive_path}. "
                  "Delete the archive to import it again, or pass --archive.")
            return 2
        if state == "none":
            code = do_import(args, archive_path)
            if code != 0 or args.command == "import":
                return code
    try:
        with open_archive(archive_path) as archive:
            if args.command == "purge":
                return do_purge(args, archive)
            if args.command == "export":
                return do_export(args, archive, output)
            code = 0
            if args.command in ("run", "sync") and source is None:
                code = do_sync(args, archive)
                if code == 2 or args.command == "sync":
                    return code
            return max(code, do_render(args, archive, output, work_dir))
    except (ArchiveLocked, ScopeMismatch) as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
