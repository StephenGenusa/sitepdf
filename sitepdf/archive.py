"""Per-site SQLite archive: pages, versions, files, and their contents."""
import hashlib
import json
import os
import sqlite3
import uuid
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sitepdf.urls import try_normalize

from sitepdf.headers import as_dict

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS site (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    start_url TEXT NOT NULL, host TEXT NOT NULL, scope_prefix TEXT NOT NULL,
    includes_json TEXT NOT NULL, excludes_json TEXT NOT NULL,
    profile TEXT NOT NULL, created_at TEXT NOT NULL,
    hide_css TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'capture');
CREATE TABLE IF NOT EXISTS run (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, started_at TEXT NOT NULL,
    finished_at TEXT, status TEXT NOT NULL, stats_json TEXT, info_json TEXT);
CREATE TABLE IF NOT EXISTS blob (
    sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL,
    stored_size INTEGER NOT NULL, encoding TEXT NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS page (
    id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL, fetch_url TEXT,
    status TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT,
    last_checked TEXT, deleted_at TEXT, redirected_to TEXT, etag TEXT,
    last_modified TEXT, check_hash TEXT, last_error TEXT);
CREATE TABLE IF NOT EXISTS page_version (
    id INTEGER PRIMARY KEY, page_id INTEGER NOT NULL REFERENCES page(id),
    run_id INTEGER REFERENCES run(id), captured_at TEXT NOT NULL,
    content_hash TEXT, html_sha256 TEXT NOT NULL REFERENCES blob(sha256),
    final_url TEXT NOT NULL, title TEXT, content_type TEXT,
    request_url TEXT, status_code INTEGER, headers_json TEXT,
    request_headers_json TEXT, record_id TEXT);
CREATE TABLE IF NOT EXISTS asset (
    id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS asset_version (
    id INTEGER PRIMARY KEY, asset_id INTEGER NOT NULL REFERENCES asset(id),
    fetched_at TEXT NOT NULL, checked_at TEXT NOT NULL,
    sha256 TEXT REFERENCES blob(sha256), content_type TEXT,
    status_code INTEGER NOT NULL, headers_json TEXT NOT NULL, etag TEXT,
    last_modified TEXT, skipped INTEGER NOT NULL DEFAULT 0,
    request_headers_json TEXT, record_id TEXT);
CREATE TABLE IF NOT EXISTS page_version_asset (
    page_version_id INTEGER NOT NULL REFERENCES page_version(id),
    asset_version_id INTEGER NOT NULL REFERENCES asset_version(id),
    request_url TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outline_entry (
    run_id INTEGER NOT NULL REFERENCES run(id), position INTEGER NOT NULL,
    level INTEGER NOT NULL, title TEXT NOT NULL, url TEXT,
    in_sidebar INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS alias (
    url TEXT PRIMARY KEY, target TEXT NOT NULL, seen_at TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'http');
CREATE TABLE IF NOT EXISTS redirect (
    id INTEGER PRIMARY KEY, request_url TEXT NOT NULL, target TEXT NOT NULL,
    status_code INTEGER NOT NULL, headers_json TEXT NOT NULL,
    first_seen TEXT NOT NULL, seen_at TEXT NOT NULL, record_id TEXT NOT NULL,
    UNIQUE (request_url, target, status_code));
CREATE INDEX IF NOT EXISTS idx_page_version_page
    ON page_version(page_id, captured_at);
CREATE INDEX IF NOT EXISTS idx_asset_version_asset
    ON asset_version(asset_id, fetched_at);
CREATE INDEX IF NOT EXISTS idx_page_version_asset_version
    ON page_version_asset(page_version_id);
"""

# already-compressed content is stored as is; everything else gets zlib
RAW_PREFIXES = ("image/", "font/", "audio/", "video/")
RAW_TYPES = {"application/zip", "application/gzip", "application/octet-stream",
             "application/pdf", "application/font-woff", "application/x-font-woff"}


# columns that CREATE TABLE IF NOT EXISTS cannot add to an archive that has the table
ADDED_COLUMNS = {
    "site": (("hide_css", "TEXT NOT NULL DEFAULT ''"),
             ("origin", "TEXT NOT NULL DEFAULT 'capture'")),
    "run": (("info_json", "TEXT"),),
    "page_version": (("content_type", "TEXT"), ("request_url", "TEXT"),
                     ("status_code", "INTEGER"), ("headers_json", "TEXT"),
                     ("request_headers_json", "TEXT"), ("record_id", "TEXT")),
    "asset_version": (("request_headers_json", "TEXT"), ("record_id", "TEXT")),
    "alias": (("kind", "TEXT NOT NULL DEFAULT 'http'"),),
}


class ArchiveLocked(Exception):
    pass


@dataclass
class SiteRow:
    start_url: str
    host: str
    scope_prefix: str
    includes: list[str]
    excludes: list[str]
    profile: str
    hide_css: str = ""   # the site's own print CSS, from --hide-css
    origin: str = "capture"  # capture: made by sync; import: read from a WARC or WACZ


@dataclass
class PageRow:
    id: int
    url: str
    fetch_url: str | None
    status: str
    first_seen: str
    last_seen: str | None
    last_checked: str | None
    deleted_at: str | None
    redirected_to: str | None
    etag: str | None
    last_modified: str | None
    check_hash: str | None
    last_error: str | None


@dataclass
class VersionRow:
    id: int
    page_id: int
    run_id: int | None
    captured_at: str
    content_hash: str | None
    html_sha256: str
    final_url: str
    title: str | None
    content_type: str | None
    request_url: str | None = None   # the URL the stored HTML was fetched from
    status_code: int | None = None
    headers: list | None = None      # [name, value] pairs as the server sent them
    request_headers: list | None = None
    record_id: str | None = None


@dataclass
class AssetVersionRow:
    id: int
    url: str
    fetched_at: str
    checked_at: str
    sha256: str | None
    content_type: str | None
    status_code: int
    headers: dict
    etag: str | None
    last_modified: str | None
    skipped: bool
    raw_headers: list | None = None  # as the server sent them; None for an old row
    request_headers: list | None = None
    record_id: str | None = None


@dataclass
class OutlineRow:
    level: int
    title: str
    url: str | None
    in_sidebar: bool


@dataclass
class RecordedFile:
    """One file response seen during a page load."""
    url: str
    status: int
    headers: dict
    body: bytes | None
    reused_version_id: int | None = None  # served from the archive, not downloaded
    skipped: bool = False                 # larger than --max-asset-size
    raw_headers: list | None = None       # [name, value] pairs as the server sent them
    request_headers: list | None = None   # the request's, without credentials


@dataclass
class RedirectRow:
    """One 3xx answer to a page request."""
    request_url: str   # as requested, not normalized
    target: str
    status_code: int
    headers: list
    first_seen: str
    seen_at: str
    record_id: str


PAGE_COLUMNS = ("id", "url", "fetch_url", "status", "first_seen", "last_seen",
                "last_checked", "deleted_at", "redirected_to", "etag",
                "last_modified", "check_hash", "last_error")
PAGE_FIELDS = set(PAGE_COLUMNS) - {"id", "url"}
VERSION_COLUMNS = ("id", "page_id", "run_id", "captured_at", "content_hash",
                   "html_sha256", "final_url", "title", "content_type")
ASSET_SELECT = ("SELECT av.*, a.url AS url FROM asset_version av "
                "JOIN asset a ON a.id = av.asset_id")


def _page(row) -> PageRow:
    return PageRow(*(row[c] for c in PAGE_COLUMNS))


def _json(text: str | None):
    return None if text is None else json.loads(text)


def _version(row) -> VersionRow:
    return VersionRow(*(row[c] for c in VERSION_COLUMNS),
                      request_url=row["request_url"], status_code=row["status_code"],
                      headers=_json(row["headers_json"]),
                      request_headers=_json(row["request_headers_json"]),
                      record_id=row["record_id"])


def _asset(row) -> AssetVersionRow:
    stored = json.loads(row["headers_json"])
    raw = None
    if isinstance(stored, list):
        # as the server sent them; the replay gets the filtered dict, as before
        from sitepdf.changes import replay_headers  # changes imports this module
        raw, stored = stored, replay_headers(stored)
    return AssetVersionRow(
        id=row["id"], url=row["url"], fetched_at=row["fetched_at"],
        checked_at=row["checked_at"], sha256=row["sha256"],
        content_type=row["content_type"], status_code=row["status_code"],
        headers=stored, etag=row["etag"],
        last_modified=row["last_modified"], skipped=bool(row["skipped"]),
        raw_headers=raw, request_headers=_json(row["request_headers_json"]),
        record_id=row["record_id"])


def new_record_id() -> str:
    """An identifier for one stored response, in the form a WARC record uses."""
    return f"urn:uuid:{uuid.uuid4()}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _store_raw(content_type: str) -> bool:
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    if kind == "image/svg+xml":
        return False
    return kind.startswith(RAW_PREFIXES) or kind in RAW_TYPES


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) sends CTRL_C_EVENT on Windows, so ask the kernel instead
        import ctypes
        import ctypes.wintypes
        if pid > 0xFFFFFFFF:
            return False  # not a Windows process id (corrupt lock value)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (ctypes.wintypes.DWORD, ctypes.wintypes.BOOL,
                                         ctypes.wintypes.DWORD)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            # access denied means the process exists but belongs to someone else
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _alive(is_alive, pid: int) -> bool:
    try:
        return bool(is_alive(pid))
    except Exception:
        return False


def acquire_lock(lock: Path, is_alive) -> None:
    me = str(os.getpid())
    for _ in range(3):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                other = int(lock.read_text().strip() or 0)
            except (OSError, ValueError):
                other = 0
            if other and other != os.getpid() and _alive(is_alive, other):
                raise ArchiveLocked(
                    f"{lock.name.removesuffix('.lock')} is being written by process "
                    f"{other}. Wait for it to finish.") from None
            # stale, unreadable, or ours: remove it and let O_EXCL decide the winner
            try:
                lock.unlink()
            except FileNotFoundError:
                pass
            continue
        with os.fdopen(fd, "w") as f:
            f.write(me)
        return
    raise ArchiveLocked(f"could not take the lock {lock.name} after 3 attempts")


def release_lock(lock: Path) -> None:
    try:
        if lock.read_text().strip() == str(os.getpid()):
            lock.unlink()
    except OSError:
        pass


class Archive:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    # file contents -------------------------------------------------------

    def _put_blob(self, data: bytes, content_type: str = "") -> str:
        sha = hashlib.sha256(data).hexdigest()
        if self.db.execute("SELECT 1 FROM blob WHERE sha256=?", (sha,)).fetchone():
            return sha
        encoding, stored = "raw", data
        if not _store_raw(content_type):
            packed = zlib.compress(data, 6)
            if len(packed) < len(data):
                encoding, stored = "zlib", packed
        self.db.execute("INSERT INTO blob VALUES (?, ?, ?, ?, ?)",
                        (sha, len(data), len(stored), encoding, stored))
        return sha

    def put_blob(self, data: bytes, content_type: str = "") -> str:
        with self.db:
            return self._put_blob(data, content_type)

    def get_blob(self, sha: str) -> bytes:
        row = self.db.execute("SELECT encoding, data FROM blob WHERE sha256=?",
                              (sha,)).fetchone()
        if row is None:
            raise KeyError(sha)
        data = bytes(row["data"])
        return zlib.decompress(data) if row["encoding"] == "zlib" else data

    def blob_size(self, sha: str) -> int:
        """The length of the stored content, without reading it."""
        row = self.db.execute("SELECT size FROM blob WHERE sha256=?", (sha,)).fetchone()
        if row is None:
            raise KeyError(sha)
        return row["size"]

    # site ----------------------------------------------------------------

    def get_site(self) -> SiteRow | None:
        row = self.db.execute("SELECT * FROM site WHERE id=1").fetchone()
        if row is None:
            return None
        return SiteRow(row["start_url"], row["host"], row["scope_prefix"],
                       json.loads(row["includes_json"]),
                       json.loads(row["excludes_json"]), row["profile"],
                       hide_css=row["hide_css"] or "", origin=row["origin"])

    def save_site(self, site: SiteRow) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO site (id, start_url, host, scope_prefix, includes_json,"
                " excludes_json, profile, created_at, hide_css, origin)"
                " VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET start_url=excluded.start_url,"
                " host=excluded.host, scope_prefix=excluded.scope_prefix,"
                " includes_json=excluded.includes_json,"
                " excludes_json=excluded.excludes_json, profile=excluded.profile,"
                " hide_css=excluded.hide_css, origin=excluded.origin",
                (site.start_url, site.host, site.scope_prefix,
                 json.dumps(site.includes), json.dumps(site.excludes),
                 site.profile, now_iso(), site.hide_css, site.origin))

    def file_path(self) -> Path:
        return Path(self.db.execute("PRAGMA database_list").fetchone()["file"])

    # runs ----------------------------------------------------------------

    def start_run(self, kind: str, info: dict | None = None) -> int:
        """info says what made the run, e.g. the tool and browser versions."""
        with self.db:
            return self.db.execute(
                "INSERT INTO run (kind, started_at, status, info_json)"
                " VALUES (?, ?, 'running', ?)",
                (kind, now_iso(), None if info is None else json.dumps(info))).lastrowid

    def add_run(self, kind: str, *, started_at: str, finished_at: str, status: str,
                stats: dict, info: dict, run_id: int | None = None) -> int:
        """A run with its own dates, for an import. Does not commit."""
        return self.db.execute(
            "INSERT INTO run (id, kind, started_at, finished_at, status, stats_json,"
            " info_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, kind, started_at, finished_at, status, json.dumps(stats),
             json.dumps(info))).lastrowid

    def run_info(self, run_id: int) -> dict:
        row = self.db.execute("SELECT info_json FROM run WHERE id=?",
                              (run_id,)).fetchone()
        return json.loads(row["info_json"]) if row and row["info_json"] else {}

    def finish_run(self, run_id: int, status: str, stats: dict) -> None:
        with self.db:
            self.db.execute(
                "UPDATE run SET finished_at=?, status=?, stats_json=? WHERE id=?",
                (now_iso(), status, json.dumps(stats), run_id))

    def last_run(self, kind: str) -> int | None:
        row = self.db.execute(
            "SELECT id FROM run WHERE kind=? AND status='done' ORDER BY id DESC LIMIT 1",
            (kind,)).fetchone()
        return None if row is None else row["id"]

    def last_live_render(self) -> int | None:
        """The newest finished render that was not made with --as-of."""
        row = self.db.execute(
            "SELECT id FROM run WHERE kind='render' AND status='done'"
            " AND json_extract(stats_json, '$.as_of') IS NULL"
            " ORDER BY id DESC LIMIT 1").fetchone()
        return None if row is None else row["id"]

    def last_run_before(self, kind: str, when: str) -> int | None:
        row = self.db.execute(
            "SELECT id FROM run WHERE kind=? AND status='done' AND started_at <= ?"
            " ORDER BY id DESC LIMIT 1", (kind, when)).fetchone()
        return None if row is None else row["id"]

    def run_started(self, run_id: int) -> str:
        return self.db.execute("SELECT started_at FROM run WHERE id=?",
                               (run_id,)).fetchone()["started_at"]

    # pages ---------------------------------------------------------------

    def get_page(self, url: str) -> PageRow | None:
        row = self.db.execute("SELECT * FROM page WHERE url=?", (url,)).fetchone()
        return None if row is None else _page(row)

    def ensure_page(self, url: str) -> PageRow:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO page (url, status, first_seen) "
                "VALUES (?, 'current', ?)", (url, now_iso()))
        return self.get_page(url)

    def update_page(self, page_id: int, **fields) -> None:
        unknown = set(fields) - PAGE_FIELDS
        if unknown:
            raise ValueError(f"unknown page fields: {', '.join(sorted(unknown))}")
        if not fields:
            return
        assignments = ", ".join(f"{name}=?" for name in fields)
        with self.db:
            self.db.execute(f"UPDATE page SET {assignments} WHERE id=?",
                            (*fields.values(), page_id))

    def save_alias(self, url: str, target: str, kind: str = "http",
                   when: str | None = None) -> None:
        """Remember that url is another address of the page at target, e.g. a redirect title.

        kind says how it was learned: http (a redirect), canonical (the page
        names target as its canonical address) or script (a script went there).
        """
        with self.db:
            self.db.execute(
                "INSERT INTO alias (url, target, seen_at, kind) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(url) DO UPDATE SET target=excluded.target,"
                " seen_at=excluded.seen_at, kind=excluded.kind",
                (url, target, when or now_iso(), kind))

    def save_redirect(self, request_url: str, target: str, status_code: int,
                      headers: list, *, when: str | None = None,
                      record_id: str | None = None) -> None:
        """Keep a 3xx answer to a page request; the same answer again only updates it.

        when and record_id are given by an import, which knows them from the file.
        """
        now = when or now_iso()
        with self.db:
            self.db.execute(
                "INSERT INTO redirect (request_url, target, status_code, headers_json,"
                " first_seen, seen_at, record_id) VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(request_url, target, status_code) DO UPDATE SET"
                " seen_at=excluded.seen_at",
                (request_url, target, status_code, json.dumps(headers), now, now,
                 record_id or new_record_id()))

    def fill_record_ids(self) -> int:
        """Give a record ID to every stored response that has none; return how many.

        Rows from before format 2 have none until they are first exported.
        """
        filled = 0
        with self.db:
            for table in ("page_version", "asset_version", "redirect"):
                rows = self.db.execute(
                    f"SELECT id FROM {table} WHERE record_id IS NULL").fetchall()
                self.db.executemany(f"UPDATE {table} SET record_id=? WHERE id=?",
                                    [(new_record_id(), r["id"]) for r in rows])
                filled += len(rows)
        return filled

    def redirects(self) -> list[RedirectRow]:
        rows = self.db.execute("SELECT * FROM redirect ORDER BY first_seen, id")
        return [RedirectRow(r["request_url"], r["target"], r["status_code"],
                            json.loads(r["headers_json"]), r["first_seen"],
                            r["seen_at"], r["record_id"]) for r in rows]

    def aliases(self) -> dict[str, str]:
        return {r["url"]: r["target"]
                for r in self.db.execute("SELECT url, target FROM alias")}

    def pages_with_status(self, *statuses: str) -> list[PageRow]:
        marks = ", ".join("?" for _ in statuses)
        rows = self.db.execute(
            f"SELECT * FROM page WHERE status IN ({marks}) ORDER BY url", statuses)
        return [_page(r) for r in rows]

    def newest_version(self, page_id: int) -> VersionRow | None:
        row = self.db.execute(
            "SELECT * FROM page_version WHERE page_id=? "
            "ORDER BY captured_at DESC, id DESC LIMIT 1", (page_id,)).fetchone()
        return None if row is None else _version(row)

    def version_at(self, page_id: int, when: str) -> VersionRow | None:
        row = self.db.execute(
            "SELECT * FROM page_version WHERE page_id=? AND captured_at <= ? "
            "ORDER BY captured_at DESC, id DESC LIMIT 1", (page_id, when)).fetchone()
        return None if row is None else _version(row)

    def version_nearest(self, page_id: int, when: str) -> VersionRow | None:
        """The version captured closest to when, before or after; on a tie the earlier."""
        row = self.db.execute(
            "SELECT * FROM page_version WHERE page_id=?"
            " ORDER BY abs(CAST(strftime('%s', captured_at) AS INTEGER)"
            " - CAST(strftime('%s', ?) AS INTEGER)), captured_at, id LIMIT 1",
            (page_id, when)).fetchone()
        return None if row is None else _version(row)

    def first_version(self, page_id: int) -> VersionRow | None:
        row = self.db.execute(
            "SELECT * FROM page_version WHERE page_id=? "
            "ORDER BY captured_at, id LIMIT 1", (page_id,)).fetchone()
        return None if row is None else _version(row)

    def set_version_content_type(self, version_id: int, value: str) -> None:
        with self.db:
            self.db.execute("UPDATE page_version SET content_type=? WHERE id=?"
                            " AND content_type IS NULL", (value, version_id))

    def version_html(self, version: VersionRow) -> str:
        return self.get_blob(version.html_sha256).decode("utf-8", "replace")

    # files ---------------------------------------------------------------

    def newest_asset_version(self, url: str) -> AssetVersionRow | None:
        row = self.db.execute(
            ASSET_SELECT + " WHERE a.url=? ORDER BY av.fetched_at DESC, av.id DESC"
            " LIMIT 1", (url,)).fetchone()
        return None if row is None else _asset(row)

    def asset_version_before(self, url: str, when: str) -> AssetVersionRow | None:
        row = self.db.execute(
            ASSET_SELECT + " WHERE a.url=? AND av.fetched_at <= ?"
            " AND av.sha256 IS NOT NULL"
            " ORDER BY av.fetched_at DESC, av.id DESC LIMIT 1", (url, when)).fetchone()
        return None if row is None else _asset(row)

    def asset_version_nearest(self, url: str, when: str) -> AssetVersionRow | None:
        """The version with a body fetched closest to when, before or after.

        An imported archive has no record of which file a page used; the one
        captured nearest the page is the best answer. On a tie, the earlier.
        """
        row = self.db.execute(
            ASSET_SELECT + " WHERE a.url=? AND av.sha256 IS NOT NULL"
            # a good answer before an error, however near the error is. Then whole
            # seconds: julianday() is a float, and would break ties by rounding
            " ORDER BY (av.status_code BETWEEN 200 AND 299) DESC,"
            " abs(CAST(strftime('%s', av.fetched_at) AS INTEGER)"
            " - CAST(strftime('%s', ?) AS INTEGER)), av.fetched_at, av.id"
            " LIMIT 1", (url, when)).fetchone()
        return None if row is None else _asset(row)

    def version_assets(self, version_id: int) -> dict[str, AssetVersionRow]:
        rows = self.db.execute(
            "SELECT pva.request_url, av.*, a.url AS url FROM page_version_asset pva"
            " JOIN asset_version av ON av.id = pva.asset_version_id"
            " JOIN asset a ON a.id = av.asset_id WHERE pva.page_version_id=?",
            (version_id,))
        return {r["request_url"]: _asset(r) for r in rows}

    def _record_file(self, f: RecordedFile, when: str) -> int:
        self.db.execute("INSERT OR IGNORE INTO asset (url, first_seen, last_seen) "
                        "VALUES (?, ?, ?)", (f.url, when, when))
        self.db.execute("UPDATE asset SET last_seen=? WHERE url=?", (when, f.url))
        if f.reused_version_id is not None:
            return f.reused_version_id
        asset_id = self.db.execute("SELECT id FROM asset WHERE url=?",
                                   (f.url,)).fetchone()[0]
        content_type = f.headers.get("content-type", "")
        sha = None if f.body is None else self._put_blob(f.body, content_type)
        newest = self.db.execute(
            "SELECT id, sha256, status_code, skipped FROM asset_version"
            " WHERE asset_id=? ORDER BY fetched_at DESC, id DESC LIMIT 1",
            (asset_id,)).fetchone()
        if (newest is not None and newest["sha256"] == sha
                and newest["status_code"] == f.status
                and bool(newest["skipped"]) == f.skipped):
            # same bytes again: confirm it is still current, keep its fetch date
            self.db.execute("UPDATE asset_version SET checked_at=? WHERE id=?",
                            (when, newest["id"]))
            return newest["id"]
        return self.db.execute(
            "INSERT INTO asset_version (asset_id, fetched_at, checked_at, sha256,"
            " content_type, status_code, headers_json, etag, last_modified, skipped,"
            " request_headers_json, record_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (asset_id, when, when, sha, content_type, f.status,
             json.dumps(f.headers if f.raw_headers is None else f.raw_headers),
             f.headers.get("etag"), f.headers.get("last-modified"), int(f.skipped),
             None if f.request_headers is None else json.dumps(f.request_headers),
             new_record_id())).lastrowid

    def save_files(self, files: list[RecordedFile]) -> None:
        when = now_iso()
        with self.db:
            for f in files:
                self._record_file(f, when)

    def save_capture(self, page_id: int, run_id: int, *, html: bytes,
                     content_hash: str | None, final_url: str, title: str | None,
                     files: list[RecordedFile],
                     content_type: str | None = None,
                     request_url: str | None = None, status_code: int | None = None,
                     headers: list | None = None,
                     request_headers: list | None = None) -> int:
        """html is what the server sent at request_url, with that status and headers."""
        when = now_iso()
        with self.db:
            sha = self._put_blob(html, "text/html")
            version_id = self.db.execute(
                "INSERT INTO page_version (page_id, run_id, captured_at, content_hash,"
                " html_sha256, final_url, title, content_type, request_url,"
                " status_code, headers_json, request_headers_json, record_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (page_id, run_id, when, content_hash, sha, final_url, title,
                 content_type, request_url, status_code,
                 None if headers is None else json.dumps(headers),
                 None if request_headers is None else json.dumps(request_headers),
                 new_record_id())).lastrowid
            for f in files:
                file_version = self._record_file(f, when)
                self.db.execute("INSERT INTO page_version_asset VALUES (?, ?, ?)",
                                (version_id, file_version, f.url))
        return version_id

    # dated inserts, for imports; none of them commits ------------------------

    def add_file_version(self, url: str, *, fetched_at: str, status_code: int,
                         headers: list | dict, request_headers: list | None = None,
                         sha256: str | None, skipped: bool = False, record_id: str,
                         checked_at: str | None = None, etag: str | None = None,
                         last_modified: str | None = None,
                         content_type: str | None = None) -> int:
        """A file version with its own date. Never merged with an existing version."""
        self.db.execute("INSERT OR IGNORE INTO asset (url, first_seen, last_seen)"
                        " VALUES (?, ?, ?)", (url, fetched_at, fetched_at))
        self.db.execute("UPDATE asset SET first_seen=min(first_seen, ?),"
                        " last_seen=max(last_seen, ?) WHERE url=?",
                        (fetched_at, fetched_at, url))
        asset_id = self.db.execute("SELECT id FROM asset WHERE url=?", (url,)).fetchone()[0]
        named = as_dict(headers)
        return self.db.execute(
            "INSERT INTO asset_version (asset_id, fetched_at, checked_at, sha256,"
            " content_type, status_code, headers_json, etag, last_modified, skipped,"
            " request_headers_json, record_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (asset_id, fetched_at, checked_at or fetched_at, sha256,
             named.get("content-type", "") if content_type is None else content_type,
             status_code, json.dumps(headers),
             named.get("etag") if etag is None else etag,
             named.get("last-modified") if last_modified is None else last_modified,
             int(skipped),
             None if request_headers is None else json.dumps(request_headers),
             record_id)).lastrowid

    def add_page_version(self, page_id: int, run_id: int | None, *, captured_at: str,
                         html_sha256: str, content_hash: str | None, final_url: str,
                         title: str | None, content_type: str | None,
                         request_url: str | None, status_code: int | None,
                         headers: list | None, request_headers: list | None = None,
                         record_id: str) -> int:
        return self.db.execute(
            "INSERT INTO page_version (page_id, run_id, captured_at, content_hash,"
            " html_sha256, final_url, title, content_type, request_url,"
            " status_code, headers_json, request_headers_json, record_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (page_id, run_id, captured_at, content_hash, html_sha256, final_url, title,
             content_type, request_url, status_code,
             None if headers is None else json.dumps(headers),
             None if request_headers is None else json.dumps(request_headers),
             record_id)).lastrowid

    def pin(self, version_id: int, file_version_id: int, request_url: str) -> None:
        """Record that a page version used a file version, asked for at request_url."""
        self.db.execute("INSERT INTO page_version_asset VALUES (?, ?, ?)",
                        (version_id, file_version_id, request_url))

    def delete_pages(self, page_ids: list[int]) -> None:
        """Remove pages, their versions and outline entries, and contents nothing else uses."""
        with self.db:
            for page_id in page_ids:
                url = self.db.execute("SELECT url FROM page WHERE id=?",
                                      (page_id,)).fetchone()[0]
                self.db.execute("DELETE FROM page_version_asset WHERE page_version_id IN"
                                " (SELECT id FROM page_version WHERE page_id=?)", (page_id,))
                self.db.execute("DELETE FROM page_version WHERE page_id=?", (page_id,))
                self.db.execute("DELETE FROM outline_entry WHERE url=?", (url,))
                self.db.execute("DELETE FROM page WHERE id=?", (page_id,))
            self.db.execute("DELETE FROM asset_version WHERE id NOT IN"
                            " (SELECT asset_version_id FROM page_version_asset)")
            self.db.execute("DELETE FROM asset WHERE id NOT IN"
                            " (SELECT asset_id FROM asset_version)")
            self.db.execute("DELETE FROM blob WHERE sha256 NOT IN"
                            " (SELECT html_sha256 FROM page_version)"
                            " AND sha256 NOT IN (SELECT sha256 FROM asset_version"
                            " WHERE sha256 IS NOT NULL)")
        self.db.execute("VACUUM")

    # outline -------------------------------------------------------------

    def save_outline(self, run_id: int, rows: list[OutlineRow]) -> None:
        with self.db:
            self.db.execute("DELETE FROM outline_entry WHERE run_id=?", (run_id,))
            self.db.executemany(
                "INSERT INTO outline_entry (run_id, position, level, title, url,"
                " in_sidebar) VALUES (?, ?, ?, ?, ?, ?)",
                [(run_id, pos, r.level, r.title, r.url, int(r.in_sidebar))
                 for pos, r in enumerate(rows)])

    def outline(self, run_id: int) -> list[OutlineRow]:
        rows = self.db.execute(
            "SELECT level, title, url, in_sidebar FROM outline_entry"
            " WHERE run_id=? ORDER BY position", (run_id,))
        return [OutlineRow(r["level"], r["title"], r["url"], bool(r["in_sidebar"]))
                for r in rows]


def _migrate_page_keys(db: sqlite3.Connection) -> None:
    """Re-key pages stored under URLs the current normalization would change."""
    moves = []
    for row in db.execute("SELECT id, url FROM page ORDER BY id").fetchall():
        key = try_normalize(row["url"])
        if key is not None and key != row["url"]:
            moves.append((row["id"], key))
    outline_moves = []
    for row in db.execute("SELECT DISTINCT url FROM outline_entry"
                          " WHERE url IS NOT NULL").fetchall():
        key = try_normalize(row["url"])
        if key is not None and key != row["url"]:
            outline_moves.append((key, row["url"]))
    if not moves and not outline_moves:
        return
    with db:
        db.executemany("UPDATE outline_entry SET url=? WHERE url=?", outline_moves)
        for old_id, key in moves:
            existing = db.execute("SELECT * FROM page WHERE url=?", (key,)).fetchone()
            if existing is None:
                db.execute("UPDATE page SET url=? WHERE id=?", (key, old_id))
                continue
            old = db.execute("SELECT * FROM page WHERE id=?", (old_id,)).fetchone()
            db.execute("UPDATE page_version SET page_id=? WHERE page_id=?",
                       (existing["id"], old_id))
            for column in ("fetch_url", "etag", "last_modified", "check_hash"):
                if existing[column] is None and old[column] is not None:
                    db.execute(f"UPDATE page SET {column}=? WHERE id=?",
                               (old[column], existing["id"]))
            db.execute("DELETE FROM page WHERE id=?", (old_id,))


@contextmanager
def open_archive(path: Path, *, is_alive=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".lock")
    acquire_lock(lock, is_alive or pid_alive)
    db = None
    try:
        db = sqlite3.connect(str(path))
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        with db:
            # columns added since the first format; old rows keep NULL or the default
            for table, added in ADDED_COLUMNS.items():
                have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                for name, kind in added:
                    if name not in have:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            db.execute("UPDATE schema_version SET version=? WHERE version=1",
                       (SCHEMA_VERSION,))
        _migrate_page_keys(db)
        row = db.execute("SELECT version FROM schema_version").fetchone()
        if row is None:
            with db:
                db.execute("INSERT INTO schema_version VALUES (?)", (SCHEMA_VERSION,))
        elif row[0] != SCHEMA_VERSION:
            raise RuntimeError(f"{path} uses archive format {row[0]}; this tool "
                               f"reads format {SCHEMA_VERSION}")
        yield Archive(db)
    finally:
        if db is not None:
            db.close()
        release_lock(lock)


@contextmanager
def open_reader(path: Path):
    """Open the archive for reading only, without the lock, for a printing thread.

    Only threads of the process that holds the lock use this. A sqlite3
    connection must stay on the thread that opened it, so each thread opens
    its own. The file is opened by plain path, not by URI, because SQLite
    refuses the URI of a network (UNC) path; query_only stops any write.
    """
    db = sqlite3.connect(str(path))
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    try:
        yield Archive(db)
    finally:
        db.close()
