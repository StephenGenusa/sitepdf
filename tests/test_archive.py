import hashlib
import os
import re
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from sitepdf.archive import (SCHEMA_VERSION, ArchiveLocked, OutlineRow,
                             RecordedFile, SiteRow, new_record_id, open_archive,
                             open_reader, pid_alive)

TABLES = {"schema_version", "site", "run", "blob", "page", "page_version",
          "asset", "asset_version", "page_version_asset", "outline_entry",
          "redirect"}


def test_open_creates_schema_and_releases_lock(tmp_path: Path):
    path = tmp_path / "archives" / "site.sqlite"
    with open_archive(path) as archive:
        names = {r[0] for r in archive.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert TABLES <= names
        assert archive.db.execute(
            "SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
        assert archive.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert (tmp_path / "archives" / "site.sqlite.lock").exists()
    assert not (tmp_path / "archives" / "site.sqlite.lock").exists()


def test_reopen_keeps_data(tmp_path: Path):
    path = tmp_path / "s.sqlite"
    with open_archive(path) as archive:
        sha = archive.put_blob(b"hello", "text/plain")
    with open_archive(path) as archive:
        assert archive.get_blob(sha) == b"hello"


def test_blobs_are_stored_once_and_compressed_by_type(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        text = b"body { color: red; }\n" * 200
        first = archive.put_blob(text, "text/css")
        second = archive.put_blob(text, "text/css")
        assert first == second
        assert archive.db.execute("SELECT COUNT(*) FROM blob").fetchone()[0] == 1
        encoding, size, stored = archive.db.execute(
            "SELECT encoding, size, stored_size FROM blob WHERE sha256=?",
            (first,)).fetchone()
        assert encoding == "zlib" and stored < size
        image = bytes(range(256)) * 4
        raw = archive.put_blob(image, "image/png")
        assert archive.db.execute(
            "SELECT encoding FROM blob WHERE sha256=?", (raw,)).fetchone()[0] == "raw"
        assert archive.get_blob(first) == text
        assert archive.get_blob(raw) == image


def test_svg_is_compressed_like_text(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        sha = archive.put_blob(b"<svg>" + b"<rect/>" * 300 + b"</svg>",
                               "image/svg+xml")
        assert archive.db.execute(
            "SELECT encoding FROM blob WHERE sha256=?", (sha,)).fetchone()[0] == "zlib"


def test_get_missing_blob_raises(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        with pytest.raises(KeyError):
            archive.get_blob("0" * 64)


def test_site_row_roundtrip_and_update(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        assert archive.get_site() is None
        row = SiteRow("https://vllm-sr.ai/docs/intro", "vllm-sr.ai", "/docs/",
                      [], ["/docs/old/"], "docusaurus")
        archive.save_site(row)
        assert archive.get_site() == row
        archive.save_site(SiteRow("https://vllm-sr.ai/docs/intro", "vllm-sr.ai",
                                  "/docs/", [], [], "generic"))
        assert archive.get_site().profile == "generic"
        assert archive.db.execute("SELECT COUNT(*) FROM site").fetchone()[0] == 1


def test_site_row_keeps_the_print_css(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        row = SiteRow("https://e.com/docs/", "e.com", "/docs/", [], [], "generic",
                      hide_css="footer { display: none }")
        archive.save_site(row)
        assert archive.get_site().hide_css == "footer { display: none }"
        assert SiteRow("u", "h", "/", [], [], "generic").hide_css == ""


def test_old_site_table_gains_hide_css(tmp_path: Path):
    import sqlite3
    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(str(path))
    db.executescript("""
        CREATE TABLE site (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            start_url TEXT NOT NULL, host TEXT NOT NULL, scope_prefix TEXT NOT NULL,
            includes_json TEXT NOT NULL, excludes_json TEXT NOT NULL,
            profile TEXT NOT NULL, created_at TEXT NOT NULL);
        INSERT INTO site VALUES (1, 'https://e.com/docs/', 'e.com', '/docs/', '[]', '[]',
                                 'generic', '2026-01-01T00:00:00+00:00');
    """)
    db.commit()
    db.close()
    with open_archive(path) as archive:
        assert archive.get_site().hide_css == ""
    with open_archive(path):  # reopening does not add it twice
        pass


def test_runs(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        assert archive.last_run("sync") is None
        first = archive.start_run("sync")
        assert archive.last_run("sync") is None  # not finished yet
        archive.finish_run(first, "done", {"visited": 3})
        assert archive.last_run("sync") == first
        render = archive.start_run("render")
        archive.finish_run(render, "done", {})
        assert archive.last_run("sync") == first
        assert archive.last_run("render") == render


def test_second_writer_is_refused_while_first_is_alive(tmp_path: Path):
    path = tmp_path / "s.sqlite"
    lock = tmp_path / "s.sqlite.lock"
    lock.write_text("424242")
    with pytest.raises(ArchiveLocked, match="424242"):
        with open_archive(path, is_alive=lambda pid: True):
            pass
    assert lock.read_text() == "424242"  # the other process's lock is untouched


def test_stale_lock_is_taken_over(tmp_path: Path):
    path = tmp_path / "s.sqlite"
    lock = tmp_path / "s.sqlite.lock"
    lock.write_text("424242")
    with open_archive(path, is_alive=lambda pid: False):
        assert lock.read_text() == str(os.getpid())
    assert not lock.exists()


def test_garbage_lock_is_taken_over(tmp_path: Path):
    path = tmp_path / "s.sqlite"
    lock = tmp_path / "s.sqlite.lock"
    lock.write_text("not-a-pid")
    with open_archive(path) as archive:
        assert lock.read_text() == str(os.getpid())
        assert archive.db.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1
    assert not lock.exists()


def test_dead_process_is_not_alive():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert not pid_alive(proc.pid)


def test_pid_alive():
    assert pid_alive(os.getpid())
    assert not pid_alive(0)


@pytest.fixture
def archive(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as a:
        yield a


def css(url: str, body: bytes = b"h1{}") -> RecordedFile:
    return RecordedFile(url, 200, {"content-type": "text/css"}, body)


def count(archive, table: str) -> int:
    return archive.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_ensure_page_and_update(archive):
    page = archive.ensure_page("https://e.com/docs/a")
    assert page.status == "current" and page.first_seen
    assert archive.ensure_page("https://e.com/docs/a").id == page.id
    archive.update_page(page.id, etag='"v1"', status="unlisted",
                        fetch_url="https://e.com/docs/a/")
    got = archive.get_page("https://e.com/docs/a")
    assert (got.etag, got.status, got.fetch_url) == ('"v1"', "unlisted",
                                                     "https://e.com/docs/a/")
    assert archive.get_page("https://e.com/nope") is None


def test_update_page_rejects_unknown_fields(archive):
    page = archive.ensure_page("https://e.com/docs/a")
    with pytest.raises(ValueError, match="bogus"):
        archive.update_page(page.id, bogus=1)


def test_pages_with_status_sorted_by_url(archive):
    for url in ("https://e.com/docs/c", "https://e.com/docs/a", "https://e.com/docs/b"):
        archive.ensure_page(url)
    gone = archive.get_page("https://e.com/docs/b")
    archive.update_page(gone.id, status="deleted")
    assert [p.url for p in archive.pages_with_status("current")] == [
        "https://e.com/docs/a", "https://e.com/docs/c"]
    assert [p.url for p in archive.pages_with_status("current", "deleted")] == [
        "https://e.com/docs/a", "https://e.com/docs/b", "https://e.com/docs/c"]


def test_save_capture_records_version_and_files(archive):
    run = archive.start_run("sync")
    page = archive.ensure_page("https://e.com/docs/a")
    big = RecordedFile("https://e.com/big.mp4", 200, {"content-type": "video/mp4"},
                       None, skipped=True)
    vid = archive.save_capture(page.id, run, html=b"<html>A</html>",
                               content_hash="h1", final_url="https://e.com/docs/a/",
                               title="A", files=[css("https://e.com/s.css"), big])
    version = archive.newest_version(page.id)
    assert version.id == vid and version.run_id == run
    assert (version.content_hash, version.title, version.final_url) == (
        "h1", "A", "https://e.com/docs/a/")
    assert archive.version_html(version) == "<html>A</html>"
    files = archive.version_assets(vid)
    assert set(files) == {"https://e.com/s.css", "https://e.com/big.mp4"}
    assert files["https://e.com/s.css"].headers == {"content-type": "text/css"}
    assert files["https://e.com/s.css"].status_code == 200
    assert files["https://e.com/big.mp4"].skipped
    assert files["https://e.com/big.mp4"].sha256 is None


def test_same_file_bytes_share_one_file_version(archive):
    run = archive.start_run("sync")
    a = archive.ensure_page("https://e.com/docs/a")
    b = archive.ensure_page("https://e.com/docs/b")
    archive.save_capture(a.id, run, html=b"A", content_hash="a",
                         final_url="https://e.com/docs/a", title=None,
                         files=[css("https://e.com/s.css")])
    archive.save_capture(b.id, run, html=b"B", content_hash="b",
                         final_url="https://e.com/docs/b", title=None,
                         files=[css("https://e.com/s.css")])
    assert count(archive, "asset_version") == 1
    archive.save_capture(b.id, run, html=b"B2", content_hash="b2",
                         final_url="https://e.com/docs/b", title=None,
                         files=[css("https://e.com/s.css", b"h1{color:red}")])
    assert count(archive, "asset_version") == 2
    newest = archive.newest_asset_version("https://e.com/s.css")
    assert newest.sha256 == hashlib.sha256(b"h1{color:red}").hexdigest()


def test_reused_file_points_at_existing_version(archive):
    run = archive.start_run("sync")
    a = archive.ensure_page("https://e.com/docs/a")
    archive.save_capture(a.id, run, html=b"A", content_hash="a",
                         final_url="https://e.com/docs/a", title=None,
                         files=[css("https://e.com/s.css")])
    stored = archive.newest_asset_version("https://e.com/s.css")
    reused = RecordedFile("https://e.com/s.css", 200, {"content-type": "text/css"},
                          None, reused_version_id=stored.id)
    vid = archive.save_capture(a.id, run, html=b"A2", content_hash="a2",
                               final_url="https://e.com/docs/a", title=None,
                               files=[reused])
    assert archive.version_assets(vid)["https://e.com/s.css"].id == stored.id
    assert count(archive, "asset_version") == 1


def test_save_files_without_a_page_version(archive):
    archive.save_files([css("https://e.com/s.css")])
    assert archive.newest_asset_version("https://e.com/s.css") is not None
    assert count(archive, "page_version") == 0


def test_asset_version_before(archive):
    archive.save_files([css("https://e.com/s.css", b"one")])
    archive.save_files([css("https://e.com/s.css", b"two")])
    first, second = [r[0] for r in archive.db.execute(
        "SELECT id FROM asset_version ORDER BY id")]
    archive.db.execute("UPDATE asset_version SET fetched_at=? WHERE id=?",
                       ("2026-01-01T00:00:00+00:00", first))
    archive.db.execute("UPDATE asset_version SET fetched_at=? WHERE id=?",
                       ("2026-02-01T00:00:00+00:00", second))
    archive.db.commit()
    url = "https://e.com/s.css"
    assert archive.asset_version_before(url, "2026-01-15T00:00:00+00:00").id == first
    assert archive.asset_version_before(url, "2025-12-01T00:00:00+00:00") is None
    assert archive.newest_asset_version(url).id == second


def test_failed_file_version_does_not_hide_a_good_older_one(archive):
    url = "https://e.com/s.css"
    archive.save_files([css(url, b"good")])
    archive.save_files([RecordedFile(url, 0, {}, None)])
    good, failed = [r[0] for r in archive.db.execute(
        "SELECT id FROM asset_version ORDER BY id")]
    archive.db.execute("UPDATE asset_version SET fetched_at=? WHERE id=?",
                       ("2026-01-01T00:00:00+00:00", good))
    archive.db.execute("UPDATE asset_version SET fetched_at=? WHERE id=?",
                       ("2026-02-01T00:00:00+00:00", failed))
    archive.db.commit()
    assert archive.asset_version_before(url, "2026-03-01T00:00:00+00:00").id == good


def test_newest_version_is_the_latest_capture(archive):
    run = archive.start_run("sync")
    page = archive.ensure_page("https://e.com/docs/a")
    archive.save_capture(page.id, run, html=b"1", content_hash="1",
                         final_url="https://e.com/docs/a", title="one", files=[])
    archive.save_capture(page.id, run, html=b"2", content_hash="2",
                         final_url="https://e.com/docs/a", title="two", files=[])
    assert archive.newest_version(page.id).title == "two"
    assert archive.newest_version(archive.ensure_page("https://e.com/x").id) is None


def test_outline_roundtrip(archive):
    run = archive.start_run("sync")
    rows = [OutlineRow(1, "Intro", "https://e.com/docs/intro", True),
            OutlineRow(1, "Guides", None, True),
            OutlineRow(2, "Never captured", "https://e.com/docs/x", True),
            OutlineRow(1, "Other pages", None, False)]
    archive.save_outline(run, rows)
    assert archive.outline(run) == rows


def test_content_type_is_stored_with_the_version(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        run = archive.start_run("sync")
        page = archive.ensure_page("https://e.com/a")
        archive.save_capture(page.id, run, html=b"<html></html>", content_hash="h",
                             final_url="https://e.com/a", title="A", files=[],
                             content_type="text/html; charset=windows-1252")
        assert archive.newest_version(page.id).content_type == \
            "text/html; charset=windows-1252"


def _add_version(archive, url, tag):
    run = archive.start_run("sync")
    page = archive.ensure_page(url)
    archive.save_capture(page.id, run, html=tag.encode(), content_hash=tag,
                         final_url=url, title=tag, files=[])
    return page.id


def test_old_page_keys_are_migrated_on_open(tmp_path: Path):
    path = tmp_path / "s.sqlite"
    with open_archive(path) as archive:
        x = _add_version(archive, "https://e.com/docs/x/index.html", "x")
        y = _add_version(archive, "https://e.com/docs/y?b=2&a=1", "y")
    with open_archive(path) as archive:
        urls = {r["url"]: r["id"] for r in archive.db.execute("SELECT * FROM page")}
        assert urls == {"https://e.com/docs/x": x, "https://e.com/docs/y?a=1&b=2": y}
        assert archive.newest_version(x).title == "x"
        assert archive.newest_version(y).title == "y"
    with open_archive(path) as archive:  # a second open changes nothing
        assert archive.db.execute("SELECT COUNT(*) FROM page").fetchone()[0] == 2


def test_outline_urls_follow_the_page_key_migration(tmp_path: Path):
    from sitepdf.modes import RenderMode
    from sitepdf.publish import select_pages
    path = tmp_path / "s.sqlite"
    old = "https://e.com/docs/x/index.html"
    with open_archive(path) as archive:
        _add_version(archive, old, "x")
        run = archive.start_run("sync")
        archive.save_outline(run, [
            OutlineRow(1, "X", old, True),
            OutlineRow(1, "Never captured", "https://e.com/docs/z/?utm_source=a", True)])
        archive.finish_run(run, "done", {})
    with open_archive(path) as archive:
        run = archive.last_run("sync")
        assert [r.url for r in archive.outline(run)] == [
            "https://e.com/docs/x", "https://e.com/docs/z"]
        entry = select_pages(archive, RenderMode()).entries[0]
        assert archive.get_page(entry.url) is not None


def test_old_page_key_merges_into_the_existing_page(tmp_path: Path):
    path = tmp_path / "s.sqlite"
    with open_archive(path) as archive:
        new = _add_version(archive, "https://e.com/docs/x", "new")
        old = _add_version(archive, "https://e.com/docs/x/index.html", "old")
        archive.update_page(new, etag='"keep"')
        archive.update_page(old, etag='"lost"', fetch_url="https://e.com/docs/x/index.html")
    with open_archive(path) as archive:
        rows = archive.db.execute("SELECT * FROM page").fetchall()
        assert [r["id"] for r in rows] == [new]
        assert rows[0]["etag"] == '"keep"'
        assert rows[0]["fetch_url"] == "https://e.com/docs/x/index.html"
        count = archive.db.execute(
            "SELECT COUNT(*) FROM page_version WHERE page_id=?", (new,)).fetchone()[0]
        assert count == 2


def test_old_page_version_table_gains_content_type(tmp_path: Path):
    import sqlite3
    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(str(path))
    db.executescript("""
        CREATE TABLE page_version (
            id INTEGER PRIMARY KEY, page_id INTEGER NOT NULL, run_id INTEGER,
            captured_at TEXT NOT NULL, content_hash TEXT,
            html_sha256 TEXT NOT NULL, final_url TEXT NOT NULL, title TEXT);
        INSERT INTO page_version (page_id, captured_at, html_sha256, final_url)
            VALUES (1, '2025-01-01T00:00:00+00:00', 'abc', 'https://e.com/a');
    """)
    db.commit()
    db.close()
    with open_archive(path) as archive:
        cols = [r[1] for r in archive.db.execute("PRAGMA table_info(page_version)")]
        assert "content_type" in cols
        row = archive.db.execute("SELECT * FROM page_version").fetchone()
        assert row["content_type"] is None and row["final_url"] == "https://e.com/a"
    with open_archive(path):  # reopening does not add it twice
        pass


def _set_time(archive, table: str, column: str, row_id: int, value: str) -> None:
    archive.db.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (value, row_id))
    archive.db.commit()


def test_versions_by_date(archive):
    run = archive.start_run("sync")
    page = archive.ensure_page("https://e.com/docs/a")
    old = archive.save_capture(page.id, run, html=b"1", content_hash="1",
                               final_url="https://e.com/docs/a", title="v1", files=[])
    new = archive.save_capture(page.id, run, html=b"2", content_hash="2",
                               final_url="https://e.com/docs/a", title="v2", files=[])
    _set_time(archive, "page_version", "captured_at", old, "2026-09-01T00:00:00+00:00")
    _set_time(archive, "page_version", "captured_at", new, "2026-10-01T00:00:00+00:00")
    assert archive.version_at(page.id, "2026-08-31T23:59:59+00:00") is None
    assert archive.version_at(page.id, "2026-09-01T00:00:00+00:00").title == "v1"
    assert archive.version_at(page.id, "2026-09-30T23:59:59+00:00").title == "v1"
    assert archive.version_at(page.id, "2026-10-02T00:00:00+00:00").title == "v2"
    assert archive.first_version(page.id).title == "v1"
    other = archive.ensure_page("https://e.com/docs/b")
    assert archive.first_version(other.id) is None


def test_runs_by_date(archive):
    first = archive.start_run("sync")
    archive.finish_run(first, "done", {})
    failed = archive.start_run("sync")
    archive.finish_run(failed, "failed", {})
    second = archive.start_run("sync")
    archive.finish_run(second, "done", {})
    _set_time(archive, "run", "started_at", first, "2026-09-01T00:00:00+00:00")
    _set_time(archive, "run", "started_at", failed, "2026-09-05T00:00:00+00:00")
    _set_time(archive, "run", "started_at", second, "2026-09-10T00:00:00+00:00")
    assert archive.run_started(second) == "2026-09-10T00:00:00+00:00"
    assert archive.last_run_before("sync", "2026-08-01T00:00:00+00:00") is None
    assert archive.last_run_before("sync", "2026-09-07T00:00:00+00:00") == first
    assert archive.last_run_before("sync", "2026-09-10T00:00:00+00:00") == second
    assert archive.last_run_before("render", "2026-12-01T00:00:00+00:00") is None


def test_reader_reads_from_another_thread_and_cannot_write(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        sha = archive.put_blob(b"hello", "text/plain")
        path = archive.file_path()
        assert path.name == "s.sqlite"
        seen = []

        def work():
            with open_reader(path) as reader:
                seen.append(reader.get_blob(sha))
                try:
                    reader.put_blob(b"other", "text/plain")
                except sqlite3.OperationalError:
                    seen.append("read-only")

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        assert seen == [b"hello", "read-only"]


def test_reader_opens_a_folder_with_uri_special_characters(tmp_path: Path):
    folder = tmp_path / "a#b%20c"
    folder.mkdir()
    with open_archive(folder / "s.sqlite") as archive:
        sha = archive.put_blob(b"hello", "text/plain")
        with open_reader(archive.file_path()) as reader:
            assert reader.get_blob(sha) == b"hello"


def test_last_live_render_skips_as_of_renders(archive):
    assert archive.last_live_render() is None
    live = archive.start_run("render")
    archive.finish_run(live, "done", {"rendered": 1, "as_of": None})
    old = archive.start_run("render")
    archive.finish_run(old, "done", {"rendered": 1, "as_of": "2026-09-10T00:00:00+00:00"})
    partial = archive.start_run("render")
    archive.finish_run(partial, "partial", {"as_of": None})
    legacy = archive.start_run("render")
    archive.finish_run(legacy, "done", {"rendered": 1})
    assert archive.last_live_render() == legacy
    archive.db.execute("DELETE FROM run WHERE id=?", (legacy,))
    assert archive.last_live_render() == live


# the archive format before status, headers and record IDs were stored
V1_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS site (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    start_url TEXT NOT NULL, host TEXT NOT NULL, scope_prefix TEXT NOT NULL,
    includes_json TEXT NOT NULL, excludes_json TEXT NOT NULL,
    profile TEXT NOT NULL, created_at TEXT NOT NULL,
    hide_css TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS run (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, started_at TEXT NOT NULL,
    finished_at TEXT, status TEXT NOT NULL, stats_json TEXT);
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
    final_url TEXT NOT NULL, title TEXT, content_type TEXT);
CREATE TABLE IF NOT EXISTS asset (
    id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS asset_version (
    id INTEGER PRIMARY KEY, asset_id INTEGER NOT NULL REFERENCES asset(id),
    fetched_at TEXT NOT NULL, checked_at TEXT NOT NULL,
    sha256 TEXT REFERENCES blob(sha256), content_type TEXT,
    status_code INTEGER NOT NULL, headers_json TEXT NOT NULL, etag TEXT,
    last_modified TEXT, skipped INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS page_version_asset (
    page_version_id INTEGER NOT NULL REFERENCES page_version(id),
    asset_version_id INTEGER NOT NULL REFERENCES asset_version(id),
    request_url TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outline_entry (
    run_id INTEGER NOT NULL REFERENCES run(id), position INTEGER NOT NULL,
    level INTEGER NOT NULL, title TEXT NOT NULL, url TEXT,
    in_sidebar INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS alias (
    url TEXT PRIMARY KEY, target TEXT NOT NULL, seen_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_page_version_page
    ON page_version(page_id, captured_at);
CREATE INDEX IF NOT EXISTS idx_asset_version_asset
    ON asset_version(asset_id, fetched_at);
CREATE INDEX IF NOT EXISTS idx_page_version_asset_version
    ON page_version_asset(page_version_id);
"""


def make_v1(path: Path) -> None:
    db = sqlite3.connect(str(path))
    db.executescript(V1_SCHEMA)
    db.execute("INSERT INTO schema_version VALUES (1)")
    db.execute("INSERT INTO site (id, start_url, host, scope_prefix, includes_json,"
               " excludes_json, profile, created_at) VALUES (1, 'https://e.com/a',"
               " 'e.com', '/', '[]', '[]', 'generic', '2026-10-01T00:00:00+00:00')")
    db.execute("INSERT INTO run (kind, started_at, finished_at, status, stats_json)"
               " VALUES ('sync', '2026-10-01T00:00:00+00:00',"
               " '2026-10-01T00:01:00+00:00', 'done', '{}')")
    for body in (b"<p>x</p>", b"h1{}"):
        db.execute("INSERT INTO blob VALUES (?, ?, ?, 'raw', ?)",
                   (hashlib.sha256(body).hexdigest(), len(body), len(body), body))
    db.execute("INSERT INTO page (url, status, first_seen) VALUES"
               " ('https://e.com/a', 'current', '2026-10-01T00:00:00+00:00')")
    db.execute("INSERT INTO page_version (page_id, run_id, captured_at, content_hash,"
               " html_sha256, final_url, title, content_type) VALUES (1, 1,"
               " '2026-10-01T00:00:10+00:00', 'h', ?, 'https://e.com/a', 'A', 'text/html')",
               (hashlib.sha256(b"<p>x</p>").hexdigest(),))
    db.execute("INSERT INTO asset (url, first_seen, last_seen) VALUES"
               " ('https://e.com/s.css', '2026-10-01T00:00:10+00:00',"
               " '2026-10-01T00:00:10+00:00')")
    db.execute("INSERT INTO asset_version (asset_id, fetched_at, checked_at, sha256,"
               " content_type, status_code, headers_json) VALUES (1,"
               " '2026-10-01T00:00:10+00:00', '2026-10-01T00:00:10+00:00', ?, 'text/css',"
               " 200, ?)", (hashlib.sha256(b"h1{}").hexdigest(),
                            '{"content-type": "text/css"}'))
    db.execute("INSERT INTO page_version_asset VALUES (1, 1, 'https://e.com/s.css')")
    db.execute("INSERT INTO alias VALUES ('https://e.com/old', 'https://e.com/a',"
               " '2026-10-01T00:00:10+00:00')")
    db.commit()
    db.close()


def test_a_version_1_archive_is_migrated_in_place(tmp_path: Path):
    path = tmp_path / "old.sqlite"
    make_v1(path)
    with open_archive(path) as archive:
        assert archive.db.execute("SELECT version FROM schema_version").fetchone()[0] == 2
        page = archive.get_page("https://e.com/a")
        version = archive.newest_version(page.id)
        assert (version.request_url, version.status_code, version.headers,
                version.request_headers, version.record_id) == (None,) * 5
        file = archive.newest_asset_version("https://e.com/s.css")
        assert file.headers == {"content-type": "text/css"}
        assert (file.raw_headers, file.request_headers, file.record_id) == (None,) * 3
        assert archive.version_assets(version.id)["https://e.com/s.css"].id == file.id
        assert archive.get_blob(version.html_sha256) == b"<p>x</p>"
        assert archive.get_site().origin == "capture"
        assert archive.db.execute("SELECT kind FROM alias").fetchone()[0] == "http"
        assert archive.db.execute("SELECT count(*) FROM redirect").fetchone()[0] == 0


def test_a_newer_archive_format_is_refused(tmp_path: Path):
    path = tmp_path / "new.sqlite"
    with open_archive(path) as archive:
        archive.db.execute("UPDATE schema_version SET version=3")
        archive.db.commit()
    with pytest.raises(RuntimeError, match="uses archive format 3"):
        with open_archive(path):
            pass


def test_record_ids_are_uuid_urns():
    assert re.fullmatch(r"urn:uuid:[0-9a-f-]{36}", new_record_id())
    assert new_record_id() != new_record_id()


def test_a_capture_keeps_status_headers_and_ids(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        page = archive.ensure_page("https://e.com/a")
        run = archive.start_run("sync", {"tool": "sitepdf 0.1.0"})
        css = RecordedFile("https://e.com/s.css", 200, {"content-type": "text/css"}, b"h1{}",
                           raw_headers=[["Content-Type", "text/css"],
                                        ["Content-Encoding", "gzip"]],
                           request_headers=[["accept", "text/css"]])
        archive.save_capture(page.id, run, html=b"<p>x</p>", content_hash="h",
                             final_url="https://e.com/a", title="A", files=[css],
                             content_type="text/html", request_url="https://e.com/a/",
                             status_code=200, headers=[["Content-Type", "text/html"]],
                             request_headers=[["accept", "text/html"]])
        version = archive.newest_version(page.id)
        assert version.request_url == "https://e.com/a/"
        assert version.status_code == 200
        assert version.headers == [["Content-Type", "text/html"]]
        assert version.request_headers == [["accept", "text/html"]]
        assert version.record_id.startswith("urn:uuid:")
        file = archive.version_assets(version.id)["https://e.com/s.css"]
        assert file.raw_headers == [["Content-Type", "text/css"], ["Content-Encoding", "gzip"]]
        assert file.headers == {"content-type": "text/css"}   # what the replay gets
        assert file.content_type == "text/css"
        assert file.request_headers == [["accept", "text/css"]]
        assert file.record_id.startswith("urn:uuid:") and file.record_id != version.record_id
        assert archive.run_info(run) == {"tool": "sitepdf 0.1.0"}
        assert archive.run_info(archive.start_run("render")) == {}


def test_a_file_without_raw_headers_is_stored_as_before(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        archive.save_files([RecordedFile("https://e.com/s.css", 200,
                                         {"content-type": "text/css"}, b"h1{}")])
        file = archive.newest_asset_version("https://e.com/s.css")
        assert file.headers == {"content-type": "text/css"} and file.raw_headers is None
        assert file.record_id.startswith("urn:uuid:")


def test_the_same_bytes_again_keep_the_file_record_id(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        f = RecordedFile("https://e.com/s.css", 200, {}, b"h1{}", raw_headers=[])
        archive.save_files([f])
        first = archive.newest_asset_version(f.url)
        assert first.raw_headers == []
        archive.save_files([f])
        assert archive.newest_asset_version(f.url).record_id == first.record_id


def test_a_redirect_seen_twice_is_one_row(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        location = [["Location", "https://e.com/a"]]
        archive.save_redirect("http://e.com/a", "https://e.com/a", 301, location)
        first = archive.redirects()
        archive.save_redirect("http://e.com/a", "https://e.com/a", 301, location)
        archive.save_redirect("http://e.com/a", "https://e.com/b", 302, [])
        rows = archive.redirects()
        assert len(rows) == 2
        assert rows[0].record_id == first[0].record_id
        assert rows[0].first_seen == first[0].first_seen
        assert rows[0].headers == location
        assert (rows[1].target, rows[1].status_code, rows[1].headers) == (
            "https://e.com/b", 302, [])


def test_an_alias_remembers_how_it_was_learned(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        archive.save_alias("https://e.com/old", "https://e.com/new")
        archive.save_alias("https://e.com/copy", "https://e.com/new", kind="canonical")
        kinds = dict(archive.db.execute("SELECT url, kind FROM alias"))
        assert kinds == {"https://e.com/old": "http", "https://e.com/copy": "canonical"}
        archive.save_alias("https://e.com/old", "https://e.com/new", kind="script")
        assert archive.db.execute("SELECT kind FROM alias WHERE url='https://e.com/old'"
                                  ).fetchone()[0] == "script"
        assert archive.aliases() == {"https://e.com/old": "https://e.com/new",
                                     "https://e.com/copy": "https://e.com/new"}


def test_a_repeated_redirect_only_updates_when_it_was_seen(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        archive.save_redirect("http://e.com/a", "https://e.com/a", 301, [["Via", "one"]])
        archive.db.execute("UPDATE redirect SET seen_at='2026-01-01T00:00:00+00:00'")
        archive.db.commit()
        archive.save_redirect("http://e.com/a", "https://e.com/a", 301, [["Via", "two"]])
        (row,) = archive.redirects()
        assert row.headers == [["Via", "one"]]   # the record is still the first answer
        assert row.seen_at > "2026-01-01T00:00:00+00:00"


def test_nearest_file_version_is_closest_in_time_either_side(tmp_path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        with archive.db:
            for day, body in (("01", b"old"), ("08", b"new")):
                archive.add_file_version(
                    "https://e.com/s.css", fetched_at=f"2026-11-{day}T10:00:05+00:00",
                    status_code=200, headers=[["Content-Type", "text/css"], ["ETag", '"x"']],
                    sha256=archive._put_blob(body, "text/css"), record_id=new_record_id())
        near = archive.asset_version_nearest
        assert archive.get_blob(near("https://e.com/s.css", "2026-11-01T10:00:00+00:00").sha256) == b"old"
        assert archive.get_blob(near("https://e.com/s.css", "2026-11-08T10:00:00+00:00").sha256) == b"new"
        assert archive.get_blob(near("https://e.com/s.css", "2026-12-25T00:00:00+00:00").sha256) == b"new"
        assert near("https://e.com/other.css", "2026-11-01T10:00:00+00:00") is None
        asset = archive.db.execute("SELECT first_seen, last_seen FROM asset").fetchone()
        assert tuple(asset) == ("2026-11-01T10:00:05+00:00", "2026-11-08T10:00:05+00:00")
        row = near("https://e.com/s.css", "2026-11-01T10:00:00+00:00")
        assert (row.content_type, row.etag, row.checked_at) == ("text/css", '"x"', row.fetched_at)


def test_nearest_ignores_bodiless_versions_and_prefers_the_earlier_on_a_tie(tmp_path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        with archive.db:
            for at, body in (("10:00:00", b"before"), ("10:00:20", b"after"), ("10:00:10", None)):
                archive.add_file_version(
                    "https://e.com/s.css", fetched_at=f"2026-11-01T{at}+00:00", status_code=200,
                    headers=[], record_id=new_record_id(),
                    sha256=None if body is None else archive._put_blob(body, "text/css"))
        row = archive.asset_version_nearest("https://e.com/s.css", "2026-11-01T10:00:10+00:00")
        assert archive.get_blob(row.sha256) == b"before"


def test_add_run_can_be_dated_in_the_past(tmp_path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        with archive.db:
            run = archive.add_run("sync", started_at="2026-11-01T10:00:00+00:00",
                                  finished_at="2026-11-08T10:00:00+00:00", status="done",
                                  stats={}, info={"import": True})
            kept = archive.add_run("render", started_at="2026-11-09T10:00:00+00:00",
                                   finished_at="2026-11-09T10:00:00+00:00", status="done",
                                   stats={}, info={}, run_id=41)
        assert kept == 41
        assert archive.last_run_before("sync", "2026-11-02T00:00:00+00:00") == run
        assert archive.last_run_before("sync", "2026-10-31T00:00:00+00:00") is None
        assert archive.run_info(run) == {"import": True}


def test_dated_page_versions_and_pins(tmp_path):
    with open_archive(tmp_path / "s.sqlite") as archive:
        with archive.db:
            page = archive.ensure_page("https://e.com/a")
            file_id = archive.add_file_version(
                "https://e.com/s.css", fetched_at="2026-11-01T10:00:05+00:00", status_code=200,
                headers=[["Content-Type", "text/css"]], sha256=archive._put_blob(b"h1{}"),
                record_id=new_record_id())
            version_id = archive.add_page_version(
                page.id, None, captured_at="2026-11-01T10:00:00+00:00",
                html_sha256=archive._put_blob(b"<h1>a</h1>"), content_hash="h",
                final_url="https://e.com/a", title="A", content_type="text/html",
                request_url="https://e.com/a", status_code=200, headers=[["Content-Type", "text/html"]],
                record_id="urn:uuid:1")
            archive.pin(version_id, file_id, "https://e.com/s.css?v=1")
        version = archive.newest_version(page.id)
        assert (version.captured_at, version.record_id, version.title) == (
            "2026-11-01T10:00:00+00:00", "urn:uuid:1", "A")
        assert list(archive.version_assets(version.id)) == ["https://e.com/s.css?v=1"]
