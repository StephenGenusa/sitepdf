"""This tool's own rows inside a WACZ, so an export can be restored without loss.

A WARC holds responses. It has no place for a page's status, the saved site
settings, the outline, or which file versions a page version was captured
with. Those are written as JSON lines under sitepdf/ in the WACZ, where other
tools ignore them.

Rows name each other by URL and record ID, never by row ID, so they can be
loaded into another database.
"""
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from sitepdf import warcread
from sitepdf.archive import PAGE_COLUMNS, Archive
from sitepdf.profiles import PROFILES
from sitepdf.urls import bare_host, plain_host_part

FORMAT = 1


@dataclass(frozen=True)
class Selection:
    """What an export holds, as row IDs; None means every row."""
    version_ids: frozenset[int] | None = None
    file_ids: frozenset[int] | None = None
    page_ids: frozenset[int] | None = None

    @property
    def everything(self) -> bool:
        return self.version_ids is None


def select(archive: Archive, *, latest: bool) -> Selection:
    """Everything, or with latest the newest version of each page that is not deleted."""
    if not latest:
        return Selection()
    versions, pages = set(), set()
    for page in archive.pages_with_status("current", "unlisted"):
        newest = archive.newest_version(page.id)
        if newest is not None:
            versions.add(newest.id)
            pages.add(page.id)
    files = set()
    for version_id in versions:
        files.update(r[0] for r in archive.db.execute(
            "SELECT asset_version_id FROM page_version_asset WHERE page_version_id=?",
            (version_id,)))
    return Selection(frozenset(versions), frozenset(files), frozenset(pages))


def _loads(text: str | None):
    return None if text is None else json.loads(text)


def _lines(path: Path, rows) -> int:
    count = 0
    with open(path, "w", encoding="utf-8", newline="\n") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            count += 1
    return count


def _site(archive: Archive, latest: bool) -> dict:
    row = archive.db.execute("SELECT * FROM site WHERE id=1").fetchone()
    return {"format": FORMAT, "latest": latest, "site": {
        "start_url": row["start_url"], "host": row["host"],
        "scope_prefix": row["scope_prefix"], "includes": json.loads(row["includes_json"]),
        "excludes": json.loads(row["excludes_json"]), "profile": row["profile"],
        "hide_css": row["hide_css"], "origin": row["origin"],
        "created_at": row["created_at"]}}


def _runs(db):
    for r in db.execute("SELECT * FROM run WHERE kind != 'import' ORDER BY id"):
        yield {"id": r["id"], "kind": r["kind"], "started_at": r["started_at"],
               "finished_at": r["finished_at"], "status": r["status"],
               "stats": _loads(r["stats_json"]), "info": _loads(r["info_json"])}


def _pages(db, chosen: Selection):
    for r in db.execute("SELECT * FROM page ORDER BY id"):
        if chosen.page_ids is None or r["id"] in chosen.page_ids:
            yield {key: r[key] for key in r.keys() if key != "id"}


def _versions(db, chosen: Selection):
    for r in db.execute("SELECT v.*, p.url AS page_url FROM page_version v"
                        " JOIN page p ON p.id = v.page_id ORDER BY v.id"):
        if chosen.version_ids is None or r["id"] in chosen.version_ids:
            yield {"record_id": r["record_id"], "page_url": r["page_url"],
                   "run": r["run_id"], "captured_at": r["captured_at"],
                   "content_hash": r["content_hash"], "html_sha256": r["html_sha256"],
                   "final_url": r["final_url"], "title": r["title"],
                   "content_type": r["content_type"], "request_url": r["request_url"],
                   "status_code": r["status_code"], "headers": _loads(r["headers_json"]),
                   "request_headers": _loads(r["request_headers_json"])}


def _files(db, chosen: Selection):
    for r in db.execute("SELECT av.*, a.url AS url FROM asset_version av"
                        " JOIN asset a ON a.id = av.asset_id ORDER BY av.id"):
        if chosen.file_ids is None or r["id"] in chosen.file_ids:
            yield {"record_id": r["record_id"], "url": r["url"],
                   "fetched_at": r["fetched_at"], "checked_at": r["checked_at"],
                   "sha256": r["sha256"], "content_type": r["content_type"],
                   "status_code": r["status_code"], "headers": json.loads(r["headers_json"]),
                   "request_headers": _loads(r["request_headers_json"]),
                   "etag": r["etag"], "last_modified": r["last_modified"],
                   "skipped": bool(r["skipped"])}


def _assets(db, chosen: Selection):
    wanted = None
    if chosen.file_ids is not None:
        wanted = {r["asset_id"] for r in db.execute("SELECT id, asset_id FROM asset_version")
                  if r["id"] in chosen.file_ids}
    for r in db.execute("SELECT * FROM asset ORDER BY id"):
        if wanted is not None and r["id"] not in wanted:
            continue
        yield {"url": r["url"], "first_seen": r["first_seen"], "last_seen": r["last_seen"]}


def _pins(db, chosen: Selection):
    for v in db.execute("SELECT id, record_id FROM page_version ORDER BY id").fetchall():
        if chosen.version_ids is not None and v["id"] not in chosen.version_ids:
            continue
        files = [[r["request_url"], r["record_id"]] for r in db.execute(
            "SELECT pva.request_url, av.record_id FROM page_version_asset pva"
            " JOIN asset_version av ON av.id = pva.asset_version_id"
            " WHERE pva.page_version_id=? ORDER BY pva.rowid", (v["id"],))]
        if files:
            yield {"version": v["record_id"], "files": files}


def _page_urls(db, chosen: Selection) -> set[str] | None:
    """The URLs of the selected pages; None when every page is selected."""
    if chosen.page_ids is None:
        return None
    return {r["url"] for r in db.execute("SELECT id, url FROM page")
            if r["id"] in chosen.page_ids}


def _outline(db, urls: set[str] | None):
    """Every sync's outline; for a selection, the newest sync's, for its pages only."""
    newest = db.execute("SELECT max(run_id) FROM outline_entry").fetchone()[0]
    for r in db.execute("SELECT * FROM outline_entry ORDER BY run_id, position"):
        if urls is not None and (r["run_id"] != newest
                                 or (r["url"] is not None and r["url"] not in urls)):
            continue
        yield {"run": r["run_id"], "position": r["position"], "level": r["level"],
               "title": r["title"], "url": r["url"], "in_sidebar": bool(r["in_sidebar"])}


def _aliases(db, urls: set[str] | None):
    for r in db.execute("SELECT * FROM alias ORDER BY url"):
        if urls is not None and r["target"] not in urls:
            continue
        yield {"url": r["url"], "target": r["target"], "seen_at": r["seen_at"],
               "kind": r["kind"]}


def _redirects(db, chosen: Selection):
    if not chosen.everything:
        return  # a selection exports no redirect records, so it lists none
    for r in db.execute("SELECT * FROM redirect ORDER BY id"):
        yield {"request_url": r["request_url"], "target": r["target"],
               "status_code": r["status_code"], "headers": json.loads(r["headers_json"]),
               "first_seen": r["first_seen"], "seen_at": r["seen_at"],
               "record_id": r["record_id"]}


def write(archive: Archive, folder: Path, selection: Selection, *,
          latest: bool) -> list[tuple[str, Path]]:
    """Write the sitepdf/ files into folder; return (path in the WACZ, file) pairs.

    Call Archive.fill_record_ids first: rows are joined by record ID.
    """
    folder.mkdir(parents=True, exist_ok=True)
    db = archive.db
    site = folder / "site.json"
    site.write_text(json.dumps(_site(archive, latest), ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    written = [("sitepdf/site.json", site)]
    urls = _page_urls(db, selection)
    for name, rows in (("runs", _runs(db)), ("pages", _pages(db, selection)),
                       ("versions", _versions(db, selection)),
                       ("assets", _assets(db, selection)),
                       ("files", _files(db, selection)), ("pins", _pins(db, selection)),
                       ("outline", _outline(db, urls)), ("aliases", _aliases(db, urls)),
                       ("redirects", _redirects(db, selection))):
        path = folder / f"{name}.jsonl"
        if _lines(path, rows):
            written.append((f"sitepdf/{name}.jsonl", path))
        else:
            # a WACZ validator reads each listed file as a table and rejects an
            # empty one; a missing file means no rows
            path.unlink()
    return written


# --- restore -----------------------------------------------------------------

BODIES_PER_COMMIT = 200
# SQLite holds no value larger than this, so no body this tool stored is larger.
# A file is read with this limit even when it says it is our own export.
MAX_BODY = 1_000_000_000
ORIGINS = ("capture", "import")


class UnknownFormat(Exception):
    """The sitepdf/ files are in a format this version does not know."""


def _dumps(value) -> str | None:
    return None if value is None else json.dumps(value)


def _rows(source: Path, names: set[str], table: str):
    """The lines of sitepdf/<table>.jsonl; none when the export left the file out."""
    name = f"sitepdf/{table}.jsonl"
    if name not in names:
        return
    with warcread.member(source, name) as stream:
        for line in warcread.lines(stream, warcread.MAX_PAGE_LINE):
            if line.strip():
                yield json.loads(line)


def _restore_bodies(archive: Archive, source: Path, names: set[str]) -> None:
    """Store the bodies the rows name; the file's other bodies (a redirect's) are not kept."""
    wanted = {r["sha256"] for r in _rows(source, names, "files")}
    wanted |= {r["html_sha256"] for r in _rows(source, names, "versions")}

    def remember(sha, body, content_type):
        if sha in wanted:
            archive._put_blob(body, content_type)

    def recall(sha):
        return archive.get_blob(sha) if sha in wanted else b""

    # what this tool exported it stored before, perhaps with a larger --max-asset-size
    # than today's, so that option is not applied; MAX_BODY is
    count = 0
    for _ in warcread.read_records(source, max_size=MAX_BODY,
                                   stats=warcread.ReadStats(), remember=remember,
                                   recall=recall):
        count += 1
        if count % BODIES_PER_COMMIT == 0:
            archive.db.commit()
    archive.db.commit()


def _on_site(url, host: str) -> bool:
    """True for an http(s) address on the site's host, with no user name or password in it."""
    try:
        parts = urlsplit(url)
        name = parts.hostname
        if not plain_host_part(parts) or not name:
            return False
    except (ValueError, AttributeError, TypeError):
        return False
    return parts.scheme in ("http", "https") and bare_host(name) == bare_host(host)


def _checked_site(site: dict, source: Path) -> dict:
    """The site settings, refused when a later sync or render could not use them safely.

    The file may come from someone else. A sync of the restored archive
    requests the start page and each page's address, so those must be web
    addresses on the site's own host.
    """
    def refuse(field: str):
        raise warcread.BadArchiveFile(
            f"{source.name} cannot be restored: its site settings hold a {field}"
            f" this tool cannot use ({site.get(field)!r}).")

    if site.get("profile") not in PROFILES:
        refuse("profile")
    if site.get("origin") not in ORIGINS:
        refuse("origin")
    host = site.get("host")
    if not isinstance(host, str) or not host or re.search(r"[@/\\?#:\s]", host):
        refuse("host")
    if not _on_site(site.get("start_url"), host):
        refuse("start_url")
    return site


def restore(archive: Archive, source: Path, *, max_size: int) -> dict:
    """Rebuild a new archive from a WACZ this tool exported; return counts of what it holds.

    Every row comes back as it was: dates, record IDs and run numbers
    included. Other row IDs are new. max_size is not applied: see
    _restore_bodies. Addresses a later sync would request are checked first.
    """
    with warcread.member(source, "sitepdf/site.json") as stream:
        head = json.loads(stream.read(warcread.MAX_PAGE_LINE))
    if head.get("format") != FORMAT:
        raise UnknownFormat(
            f"{source.name} holds sitepdf data in format {head.get('format')}; this version"
            f" reads format {FORMAT}. Use a newer version of this tool.")
    site = _checked_site(head["site"], source)
    with warcread._zip(source) as z:
        names = set(z.namelist())
    _restore_bodies(archive, source, names)
    db = archive.db
    missing = 0

    def lacks_body(sha: str | None) -> bool:
        nonlocal missing
        if sha is None or db.execute("SELECT 1 FROM blob WHERE sha256=?", (sha,)).fetchone():
            return False
        missing += 1
        return True

    with db:
        db.execute(
            "INSERT INTO site (id, start_url, host, scope_prefix, includes_json,"
            " excludes_json, profile, created_at, hide_css, origin)"
            " VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (site["start_url"], site["host"], site["scope_prefix"],
             json.dumps(site["includes"]), json.dumps(site["excludes"]), site["profile"],
             site["created_at"], site["hide_css"], site["origin"]))
        for r in _rows(source, names, "runs"):
            db.execute("INSERT INTO run (id, kind, started_at, finished_at, status,"
                       " stats_json, info_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (r["id"], r["kind"], r["started_at"], r["finished_at"], r["status"],
                        _dumps(r["stats"]), _dumps(r["info"])))
        columns = [c for c in PAGE_COLUMNS if c != "id"]
        pages: dict[str, int] = {}
        for r in _rows(source, names, "pages"):
            if not _on_site(r["url"], site["host"]):
                raise warcread.BadArchiveFile(
                    f"{source.name} cannot be restored: it lists a page outside the site"
                    f" ({r['url']!r}).")
            for field in ("fetch_url", "redirected_to"):
                # an address a sync would request; one off the site is dropped
                if r.get(field) is not None and not _on_site(r[field], site["host"]):
                    r[field] = None
            pages[r["url"]] = db.execute(
                f"INSERT INTO page ({', '.join(columns)})"
                f" VALUES ({', '.join('?' * len(columns))})",
                [r.get(c) for c in columns]).lastrowid
        assets: dict[str, int] = {}
        for r in _rows(source, names, "assets"):
            assets[r["url"]] = db.execute(
                "INSERT INTO asset (url, first_seen, last_seen) VALUES (?, ?, ?)",
                (r["url"], r["first_seen"], r["last_seen"])).lastrowid
        files: dict[str, int] = {}
        for r in _rows(source, names, "files"):
            if lacks_body(r["sha256"]):
                continue
            files[r["record_id"]] = db.execute(
                "INSERT INTO asset_version (asset_id, fetched_at, checked_at, sha256,"
                " content_type, status_code, headers_json, etag, last_modified, skipped,"
                " request_headers_json, record_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (assets[r["url"]], r["fetched_at"], r["checked_at"], r["sha256"],
                 r["content_type"], r["status_code"], json.dumps(r["headers"]), r["etag"],
                 r["last_modified"], int(r["skipped"]), _dumps(r["request_headers"]),
                 r["record_id"])).lastrowid
        versions: dict[str, int] = {}
        for r in _rows(source, names, "versions"):
            if lacks_body(r["html_sha256"]):
                continue
            versions[r["record_id"]] = db.execute(
                "INSERT INTO page_version (page_id, run_id, captured_at, content_hash,"
                " html_sha256, final_url, title, content_type, request_url,"
                " status_code, headers_json, request_headers_json, record_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (pages[r["page_url"]], r["run"], r["captured_at"], r["content_hash"],
                 r["html_sha256"], r["final_url"], r["title"], r["content_type"],
                 r["request_url"], r["status_code"], _dumps(r["headers"]),
                 _dumps(r["request_headers"]), r["record_id"])).lastrowid
        if missing:
            raise warcread.BadArchiveFile(
                f"{source.name} is missing the bodies of {missing} stored responses.")
        for r in _rows(source, names, "pins"):
            for request_url, record_id in r["files"]:
                archive.pin(versions[r["version"]], files[record_id], request_url)
        for r in _rows(source, names, "outline"):
            db.execute("INSERT INTO outline_entry (run_id, position, level, title, url,"
                       " in_sidebar) VALUES (?, ?, ?, ?, ?, ?)",
                       (r["run"], r["position"], r["level"], r["title"], r["url"],
                        int(r["in_sidebar"])))
        for r in _rows(source, names, "aliases"):
            db.execute("INSERT INTO alias (url, target, seen_at, kind) VALUES (?, ?, ?, ?)",
                       (r["url"], r["target"], r["seen_at"], r["kind"]))
        for r in _rows(source, names, "redirects"):
            db.execute("INSERT INTO redirect (request_url, target, status_code,"
                       " headers_json, first_seen, seen_at, record_id)"
                       " VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (r["request_url"], r["target"], r["status_code"],
                        json.dumps(r["headers"]), r["first_seen"], r["seen_at"],
                        r["record_id"]))
    return {"pages": len(pages), "versions": len(versions), "files": len(files)}
