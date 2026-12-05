"""Import a WARC, or a WACZ another tool made, into a new archive.

Such a file does not say which responses are pages, which files a page used
or how the site is laid out. So every response is first stored as a file.
Then the ones that are pages are promoted to pages, the redirects are
resolved, and an outline is built from the page list or the site's sidebar.
"""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit

from sitepdf.archive import Archive, OutlineRow, SiteRow, new_record_id
from sitepdf.changes import content_hash
from sitepdf.headers import as_dict
from sitepdf.manifest import build_entries
from sitepdf.profiles import detect_profile, get_profile
from sitepdf.sidebar import NavNode, count_links, prune_to_scope
from sitepdf.titles import page_title
from sitepdf.urls import bare_host, normalize_scope_prefix, try_normalize
from sitepdf.warcread import ListedPage, ReadStats, read_records

HTML_TYPES = ("text/html", "application/xhtml+xml")
MAX_HOPS = 10
COMMIT_EVERY = 500
IS_HTML = ("av.status_code=200 AND av.sha256 IS NOT NULL AND ("
           + " OR ".join(f"lower(av.content_type) LIKE '{kind}%'" for kind in HTML_TYPES) + ")")
STAGED = "FROM asset_version av JOIN asset a ON a.id=av.asset_id"


class NothingToImport(Exception):
    """The file holds no HTML page that passes the filters."""


@dataclass
class ImportStats:
    pages: int = 0
    versions: int = 0
    files: int = 0
    skipped_files: int = 0
    listed_missing: list[str] = field(default_factory=list)
    not_html: list[str] = field(default_factory=list)
    read: ReadStats = field(default_factory=ReadStats)


@dataclass
class _Page:
    key: str                # the page's address in the archive
    raw: str                # the address as the file has it
    title: str | None = None  # from the page list


@dataclass
class _Redirect:
    row_id: int
    source: str
    target: str
    status: int
    headers: list
    when: str
    record_id: str


def _text(body: bytes, content_type: str | None) -> str:
    """The HTML as text, by the charset its content type names."""
    match = re.search(r"charset=\s*[\"']?([\w.:-]+)", content_type or "", re.I)
    try:
        return body.decode(match.group(1) if match else "utf-8", "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


def _stage(archive: Archive, records) -> None:
    """Step 1: store every response as a file version.

    records(remember) gives the responses; it calls remember(sha256, body,
    content_type) for each new body.
    """
    def remember(sha, body, content_type):
        archive._put_blob(body, content_type)

    count = 0
    for record in records(remember):
        archive.add_file_version(
            record.url, fetched_at=record.date, status_code=record.status,
            headers=record.headers, sha256=record.sha256, skipped=record.too_large,
            record_id=record.record_id or new_record_id())
        count += 1
        if count % COMMIT_EVERY == 0:
            archive.db.commit()
    archive.db.commit()


def _redirects(archive: Archive) -> list[_Redirect]:
    """Step 2: every stored 3xx answer that names where it goes."""
    found = []
    for row in archive.db.execute(
            f"SELECT av.id, a.url, av.status_code, av.headers_json, av.fetched_at,"
            f" av.record_id {STAGED} WHERE av.status_code BETWEEN 300 AND 399"
            " ORDER BY av.fetched_at, av.id"):
        headers = json.loads(row["headers_json"])
        location = as_dict(headers).get("location")
        if not location:
            continue
        try:
            target = urldefrag(urljoin(row["url"], location.strip())).url
        except ValueError:
            continue
        found.append(_Redirect(row["id"], row["url"], target, row["status_code"], headers,
                               row["fetched_at"], row["record_id"]))
    return found


def _follow(start: str | None, hop: dict[str, str], done) -> str | None:
    """Follow start through hop until done(address) is true; None when it never is."""
    address = start
    for _ in range(MAX_HOPS + 1):
        if address is None:
            return None
        if done(address):
            return address
        address = hop.get(address)
    return None


def _choose_pages(archive: Archive, listed: list[ListedPage] | None,
                  by_key: dict[str, str], stats: ImportStats) -> list[_Page]:
    """Step 3, before the filters: the pages, in order."""
    html: dict[str, str] = {}  # key -> the first address stored for it
    for row in archive.db.execute(f"SELECT a.url {STAGED} WHERE {IS_HTML} ORDER BY av.id"):
        key = try_normalize(row["url"])
        if key is not None:
            html.setdefault(key, row["url"])
    pages: dict[str, _Page] = {}
    if listed is None:
        host = None
        for key, raw in html.items():
            host = host or bare_host(urlsplit(raw).netloc)
            if bare_host(urlsplit(raw).netloc) == host:
                pages[key] = _Page(key, raw)
        return list(pages.values())
    stored = {try_normalize(row["url"]) for row in archive.db.execute("SELECT url FROM asset")}
    for item in listed:
        start = try_normalize(item.url)
        key = _follow(start, by_key, html.__contains__)
        if key is None:
            end = _follow(start, by_key, lambda address: address not in by_key)
            (stats.not_html if end in stored else stats.listed_missing).append(item.url)
        elif key not in pages:
            pages[key] = _Page(key, html[key], item.title)
    return list(pages.values())


def _filtered(pages: list[_Page], scope: str | None, includes, excludes) -> list[_Page]:
    """Step 3, the filters: --include, --exclude and --scope, as a sync applies them."""
    if not pages:
        return []
    host = bare_host(urlsplit(pages[0].raw).netloc)
    prefix = normalize_scope_prefix(scope) if scope else None
    kept = []
    for page in pages:
        parts = urlsplit(page.raw)
        if includes and not any(re.search(p, page.raw) for p in includes):
            continue
        if any(re.search(p, page.raw) for p in excludes):
            continue
        if (prefix and bare_host(parts.netloc) == host
                and not ((parts.path or "/").rstrip("/") + "/").startswith(prefix)):
            continue
        kept.append(page)
    return kept


def _newest_html(archive: Archive, page: _Page) -> str:
    row = archive.db.execute(
        f"SELECT av.sha256, av.content_type {STAGED} WHERE a.url=? AND {IS_HTML}"
        " ORDER BY av.fetched_at DESC, av.id DESC LIMIT 1", (page.raw,)).fetchone()
    return _text(archive.get_blob(row["sha256"]), row["content_type"])


def _promote(archive: Archive, pages: list[_Page], run_id: int, selector: str) -> int:
    """Step 6: the stored HTML of each page becomes its versions. Returns how many."""
    by_key = {page.key: page for page in pages}
    rows = archive.db.execute(
        f"SELECT av.*, a.url AS url {STAGED} WHERE {IS_HTML}"
        " ORDER BY av.fetched_at, av.id").fetchall()
    made, seen = 0, {}
    for row in rows:
        page = by_key.get(try_normalize(row["url"]))
        if page is None:
            continue
        html = _text(archive.get_blob(row["sha256"]), row["content_type"])
        stored = archive.ensure_page(page.key)
        archive.add_page_version(
            stored.id, run_id, captured_at=row["fetched_at"], html_sha256=row["sha256"],
            content_hash=content_hash(html, selector) or content_hash(html, "body"),
            final_url=row["url"], title=page.title or page_title(html, selector),
            content_type=row["content_type"], request_url=row["url"], status_code=200,
            headers=json.loads(row["headers_json"]), record_id=row["record_id"])
        archive.db.execute("DELETE FROM asset_version WHERE id=?", (row["id"],))
        _, first, _ = seen.get(page.key, (None, row["fetched_at"], None))
        seen[page.key] = (stored.id, first, row["fetched_at"])
        made += 1
    for key, (page_id, first, last) in seen.items():
        archive.update_page(page_id, first_seen=first, last_seen=last, last_checked=last,
                            fetch_url=by_key[key].raw)
    return made


def _resolve_redirects(archive: Archive, redirects: list[_Redirect],
                       by_key: dict[str, str], page_keys: set[str]) -> None:
    """Step 7: page redirects are kept as redirects; a file redirect becomes the file."""
    by_address = {r.source: r.target for r in redirects}

    def has_body(address: str) -> bool:
        return archive.asset_version_nearest(address, "2000-01-01T00:00:00+00:00") is not None

    # the 3xx answers go first, so that none of them is taken for a file's body
    archive.db.executemany("DELETE FROM asset_version WHERE id=?",
                           [(r.row_id,) for r in redirects])
    for r in redirects:
        source_key = try_normalize(r.source)
        page_key = _follow(source_key, by_key, page_keys.__contains__)
        if page_key is not None:
            archive.save_redirect(r.source, r.target, r.status, r.headers, when=r.when,
                                  record_id=r.record_id)
            if source_key != page_key:
                archive.save_alias(source_key, page_key, "http", when=r.when)
        else:
            end = _follow(r.target, by_address, has_body)
            found = archive.asset_version_nearest(end, r.when) if end else None
            if found is None:
                archive.add_file_version(r.source, fetched_at=r.when, status_code=0,
                                         headers=[], sha256=None, record_id=new_record_id())
            else:
                archive.add_file_version(
                    r.source, fetched_at=r.when, status_code=found.status_code,
                    headers=found.raw_headers if found.raw_headers is not None else found.headers,
                    sha256=found.sha256, record_id=new_record_id())


def _titles(archive: Archive, pages: list[_Page]) -> dict[str, str | None]:
    out = {}
    for page in pages:
        version = archive.newest_version(archive.get_page(page.key).id)
        out[page.key] = page.title or (version.title if version else None)
    return out


def _to_keys(nodes: list[NavNode], key_of) -> list[NavNode]:
    """The nodes with each address replaced by its page's key; links to no page are dropped."""
    def allowed(url: str) -> bool:
        return key_of(url) is not None
    return [NavNode(n.title, key_of(n.url) if n.url else None, _to_keys_children(n, key_of))
            for n in prune_to_scope(nodes, allowed)]


def _to_keys_children(node: NavNode, key_of) -> list[NavNode]:
    return [NavNode(c.title, key_of(c.url) if c.url else None, _to_keys_children(c, key_of))
            for c in node.children]


def _outline(archive: Archive, pages: list[_Page], outline: list[NavNode] | None,
             by_key: dict[str, str], profile, start_raw: str, start_html: str,
             prefix: str) -> list[OutlineRow]:
    """Step 8: from the page list's groups, else the site's sidebar, else one flat list."""
    keys = {page.key for page in pages}
    titles = _titles(archive, pages)
    listed_titles = {page.key for page in pages if page.title}

    def key_of(url: str) -> str | None:
        return _follow(try_normalize(url), by_key, keys.__contains__)

    start = pages[0].key
    if outline is not None:
        entries = build_entries(start, _to_keys(outline, key_of), [], "/")
        return [OutlineRow(e.level, e.title or (titles.get(e.url) or e.url if e.url else ""),
                           e.url, e.in_sidebar) for e in entries]
    sidebar = _to_keys(profile.parse_sidebar(start_html, start_raw), key_of)
    if count_links(sidebar) > 0:
        entries = build_entries(start, sidebar, [page.key for page in pages], prefix)
        return [OutlineRow(e.level, e.title, e.url, e.in_sidebar) for e in entries]
    # a title from the page list prints as given; any other gives way to the page's own
    return [OutlineRow(1, titles[page.key] or page.key, page.key, page.key in listed_titles)
            for page in pages]


def import_foreign(archive: Archive, source: Path, *, listed: list[ListedPage] | None,
                   outline: list[NavNode] | None = None, scope: str | None = None,
                   includes: list[str] = (), excludes: list[str] = (),
                   profile: str | None = None, max_size: int) -> ImportStats:
    """Fill a new archive from a WARC or WACZ file this tool did not write.

    listed is the page list (from the WACZ or from --pages), or None for a
    bare WARC. outline is the --pages list's groups.
    """
    stats = ImportStats()

    def records(remember):
        return read_records(source, max_size=max_size, stats=stats.read,
                            remember=remember, recall=archive.get_blob)

    return import_records(archive, records, name=source.name, listed=listed,
                          outline=outline, scope=scope, includes=includes,
                          excludes=excludes, profile=profile, stats=stats)


def import_records(archive: Archive, records, *, name: str,
                   listed: list[ListedPage] | None, outline: list[NavNode] | None = None,
                   scope: str | None = None, includes: list[str] = (),
                   excludes: list[str] = (), profile: str | None = None,
                   stats: ImportStats | None = None) -> ImportStats:
    """Fill a new archive from the responses a reader gives.

    records(remember) yields warcread.Record objects and calls
    remember(sha256, body, content_type) for each body. name is what was
    read, for messages.
    """
    stats = stats if stats is not None else ImportStats()
    _stage(archive, records)
    with archive.db:
        redirects = _redirects(archive)
        by_key = {}
        for r in redirects:
            source_key, target_key = try_normalize(r.source), try_normalize(r.target)
            if source_key and target_key and source_key != target_key:
                by_key[source_key] = target_key
        pages = _filtered(_choose_pages(archive, listed, by_key, stats),
                          scope, includes, excludes)
        if not pages:
            raise NothingToImport(name)
        start_raw = pages[0].raw
        start_html = _newest_html(archive, pages[0])
        chosen = get_profile(profile) if profile else detect_profile(start_html)
        prefix = normalize_scope_prefix(scope) if scope else "/"
        archive.save_site(SiteRow(
            start_url=pages[0].key, host=bare_host(urlsplit(start_raw).netloc),
            scope_prefix=prefix, includes=list(includes), excludes=list(excludes),
            profile=chosen.name, origin="import"))
        keys = {page.key for page in pages}
        dates = [row["fetched_at"] for row in archive.db.execute(
            f"SELECT av.fetched_at, a.url {STAGED} WHERE {IS_HTML}")
            if try_normalize(row["url"]) in keys]
        run_id = archive.add_run("sync", started_at=min(dates), finished_at=max(dates),
                                 status="done", stats={}, info={"import": True})
        stats.versions = _promote(archive, pages, run_id, chosen.content_selector)
        _resolve_redirects(archive, redirects, by_key, keys)
        archive.save_outline(run_id, _outline(archive, pages, outline, by_key, chosen,
                                              start_raw, start_html, prefix))
        archive.db.execute(
            "DELETE FROM asset WHERE id NOT IN (SELECT asset_id FROM asset_version)")
    count = archive.db.execute
    stats.pages = len(pages)
    stats.files = count("SELECT count(*) FROM asset_version"
                        " WHERE sha256 IS NOT NULL").fetchone()[0]
    stats.skipped_files = count("SELECT count(*) FROM asset_version"
                                " WHERE skipped=1").fetchone()[0]
    return stats
