import json
from pathlib import Path

import pytest

from sitepdf import sidecar
from sitepdf.archive import open_archive
from tests.interchange_fixture import GONE, make_archive

NAMES = ("site.json", "runs.jsonl", "pages.jsonl", "versions.jsonl", "assets.jsonl",
         "files.jsonl", "pins.jsonl", "outline.jsonl", "aliases.jsonl", "redirects.jsonl")


@pytest.fixture
def archive(tmp_path: Path):
    make_archive(tmp_path / "a.sqlite")
    with open_archive(tmp_path / "a.sqlite") as a:
        yield a


def load(pairs, name):
    text = dict(pairs)[name].read_text(encoding="utf-8")
    if name.endswith(".json"):
        return json.loads(text)
    return [json.loads(line) for line in text.splitlines()]


def write(archive, folder: Path, latest: bool):
    return sidecar.write(archive, folder, sidecar.select(archive, latest=latest),
                         latest=latest)


def test_fill_record_ids_fills_only_the_missing(archive):
    before = {r[0] for r in archive.db.execute("SELECT record_id FROM page_version") if r[0]}
    assert archive.fill_record_ids() == 1          # page B's format 1 version
    after = {r[0] for r in archive.db.execute("SELECT record_id FROM page_version")}
    assert None not in after and before <= after
    assert archive.fill_record_ids() == 0


def test_everything_is_written_by_default(archive, tmp_path):
    archive.fill_record_ids()
    files = write(archive, tmp_path / "out", latest=False)
    assert [name for name, _ in files][0] == "sitepdf/site.json"
    assert {name for name, _ in files} == {f"sitepdf/{n}" for n in NAMES}
    site = load(files, "sitepdf/site.json")
    assert (site["format"], site["latest"]) == (1, False)
    assert site["site"]["origin"] == "capture" and site["site"]["excludes"] == ["/changelog"]
    assert site["site"]["created_at"]
    assert len(load(files, "sitepdf/pages.jsonl")) == 4
    versions = load(files, "sitepdf/versions.jsonl")
    assert len(versions) == 5
    assert all(v["record_id"] and v["html_sha256"] and v["page_url"] for v in versions)
    full = next(v for v in versions if v["content_hash"] == "a2")
    assert full["headers"][0] == ["Content-Type", "text/html; charset=utf-8"]
    assert full["request_headers"][1] == ["if-none-match", '"a1"']
    files_rows = load(files, "sitepdf/files.jsonl")
    assert any(f["sha256"] is None for f in files_rows)            # the file that failed
    assert any(isinstance(f["headers"], dict) for f in files_rows)  # stored as before
    assert any(isinstance(f["headers"], list) for f in files_rows)
    pins = load(files, "sitepdf/pins.jsonl")
    pinned = {rid for line in pins for _, rid in line["files"]}
    assert any(f["record_id"] not in pinned for f in files_rows)   # the unpinned file
    assert {line["version"] for line in pins} <= {v["record_id"] for v in versions}
    assert len(load(files, "sitepdf/assets.jsonl")) == len({f["url"] for f in files_rows})
    assert {a["kind"] for a in load(files, "sitepdf/aliases.jsonl")} == {
        "http", "canonical", "script"}
    (redirect,) = load(files, "sitepdf/redirects.jsonl")
    assert redirect["status_code"] == 301 and redirect["headers"][0][0] == "Location"
    runs = load(files, "sitepdf/runs.jsonl")
    assert [r["kind"] for r in runs] == ["sync", "sync", "render"]
    assert runs[0]["info"] == {"tool": "sitepdf 0.1.0"} and runs[0]["stats"] == {"visited": 2}
    assert len(load(files, "sitepdf/outline.jsonl")) == 6
    text = dict(files)["sitepdf/versions.jsonl"].read_text(encoding="utf-8")
    assert "Ünï côdé" in text and "ünï" in text


def test_latest_leaves_out_old_versions_and_deleted_pages(archive, tmp_path):
    archive.fill_record_ids()
    files = write(archive, tmp_path / "out", latest=True)
    assert load(files, "sitepdf/site.json")["latest"] is True
    pages = {p["url"] for p in load(files, "sitepdf/pages.jsonl")}
    assert GONE not in pages and len(pages) == 3
    versions = load(files, "sitepdf/versions.jsonl")
    assert len(versions) == 3 and len({v["page_url"] for v in versions}) == 3
    assert "a1" not in {v["content_hash"] for v in versions}
    kept = {f["record_id"] for f in load(files, "sitepdf/files.jsonl")}
    pinned = {rid for line in load(files, "sitepdf/pins.jsonl") for _, rid in line["files"]}
    assert kept == pinned and len(kept) == 4


def test_import_runs_are_not_written(archive, tmp_path):
    archive.start_run("import", {"file": "x.wacz"})
    files = write(archive, tmp_path / "out", latest=False)
    assert "import" not in {r["kind"] for r in load(files, "sitepdf/runs.jsonl")}


def test_a_table_without_rows_writes_no_file(archive, tmp_path):
    # the WACZ validator reads every listed file as a table and rejects an empty one
    archive.db.execute("DELETE FROM alias")
    archive.db.execute("DELETE FROM redirect")
    archive.db.commit()
    files = write(archive, tmp_path / "out", latest=False)
    names = {name for name, _ in files}
    assert "sitepdf/aliases.jsonl" not in names and "sitepdf/redirects.jsonl" not in names
    assert "sitepdf/pages.jsonl" in names
    assert not (tmp_path / "out" / "aliases.jsonl").exists()


def test_latest_leaves_deleted_pages_out_of_the_outline_aliases_and_redirects(archive, tmp_path):
    archive.fill_record_ids()
    archive.save_alias("https://e.com/docs/was-gone", GONE, "http")
    files = write(archive, tmp_path / "out", latest=True)
    outline = load(files, "sitepdf/outline.jsonl")
    newest_sync = max(r["id"] for r in load(files, "sitepdf/runs.jsonl") if r["kind"] == "sync")
    assert {o["run"] for o in outline} == {newest_sync}
    assert GONE not in {o["url"] for o in outline} and len(outline) == 4
    targets = {a["target"] for a in load(files, "sitepdf/aliases.jsonl")}
    assert GONE not in targets and len(targets) == 2
    assert "sitepdf/redirects.jsonl" not in {name for name, _ in files}  # none are exported


# --- restore ---------------------------------------------------------------

TABLES = {  # table -> columns compared, in a row order that does not depend on row ids
    "site": "start_url, host, scope_prefix, includes_json, excludes_json, profile, hide_css, origin, created_at",
    "run": "id, kind, started_at, finished_at, status, stats_json, info_json",
    "page": "url, fetch_url, status, first_seen, last_seen, last_checked, deleted_at, redirected_to,"
            " etag, last_modified, check_hash, last_error",
    "alias": "url, target, seen_at, kind",
    "redirect": "request_url, target, status_code, headers_json, first_seen, seen_at, record_id",
    "asset": "url, first_seen, last_seen",
    "outline_entry": "run_id, position, level, title, url, in_sidebar",
    "blob": "sha256, size",
}
JOINED = {
    "page_version": "SELECT p.url, v.run_id, v.captured_at, v.content_hash, v.html_sha256, v.final_url,"
                    " v.title, v.content_type, v.request_url, v.status_code, v.headers_json,"
                    " v.request_headers_json, v.record_id FROM page_version v JOIN page p ON p.id=v.page_id",
    "asset_version": "SELECT a.url, av.fetched_at, av.checked_at, av.sha256, av.content_type, av.status_code,"
                     " av.headers_json, av.request_headers_json, av.etag, av.last_modified, av.skipped,"
                     " av.record_id FROM asset_version av JOIN asset a ON a.id=av.asset_id",
    "pins": "SELECT v.record_id, av.record_id, pva.request_url FROM page_version_asset pva"
            " JOIN page_version v ON v.id=pva.page_version_id"
            " JOIN asset_version av ON av.id=pva.asset_version_id",
}


def _plain(value):
    """JSON text compares by meaning: key order and spacing do not survive a round trip."""
    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.dumps(json.loads(value), sort_keys=True)
        except ValueError:
            return value
    return value


def snapshot(archive):
    def rows(sql):
        return sorted((tuple(_plain(v) for v in row) for row in archive.db.execute(sql)), key=repr)
    out = {name: rows(f"SELECT {cols} FROM {name}") for name, cols in TABLES.items()}
    out.update({name: rows(sql) for name, sql in JOINED.items()})
    out["run"] = [r for r in out["run"] if r[1] != "import"]
    return out


@pytest.fixture
def exported(tmp_path, monkeypatch):
    """(the snapshot of the archive after export, its bodies, the .wacz)."""
    from site_pdf import main
    monkeypatch.chdir(tmp_path)
    make_archive(tmp_path / "archives" / "e.sqlite")
    assert main(["export", "https://e.com/docs/", "--archive", "archives/e.sqlite"]) == 0
    with open_archive(tmp_path / "archives" / "e.sqlite") as original:
        want = snapshot(original)            # after export, so filled record ids are included
        bodies = {sha: original.get_blob(sha) for sha, _ in want["blob"]}
    return want, bodies, tmp_path / "e.wacz"


def rezip(source: Path, target: Path, change) -> None:
    """Copy a zip; change(name, data) returns the new data, or None to leave the file out."""
    import zipfile
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, "w") as new:
        for name in old.namelist():
            data = change(name, old.read(name))
            if data is not None:
                new.writestr(name, data)


def test_export_then_restore_gives_the_same_archive(exported, tmp_path):
    want, bodies, wacz = exported
    with open_archive(tmp_path / "back.sqlite") as back:
        counts = sidecar.restore(back, wacz, max_size=10)
        got = snapshot(back)
        for name in want:
            assert got[name] == want[name], name
        assert {sha: back.get_blob(sha) for sha, _ in want["blob"]} == bodies
        assert counts == {"pages": 4, "versions": 5, "files": len(want["asset_version"])}


def test_restoring_a_restored_export_changes_nothing(exported, tmp_path):
    from site_pdf import main
    want, _, wacz = exported
    with open_archive(tmp_path / "archives" / "back.sqlite") as back:
        sidecar.restore(back, wacz, max_size=10)
    assert main(["export", "https://e.com/docs/", "--archive", "archives/back.sqlite",
                 "--output", "again.wacz"]) == 0
    with open_archive(tmp_path / "third.sqlite") as third:
        sidecar.restore(third, tmp_path / "again.wacz", max_size=10)
        assert snapshot(third) == want


def test_a_latest_export_restores_what_it_holds(tmp_path, monkeypatch):
    from site_pdf import main
    monkeypatch.chdir(tmp_path)
    make_archive(tmp_path / "archives" / "e.sqlite")
    assert main(["export", "https://e.com/docs/", "--archive", "archives/e.sqlite", "--latest"]) == 0
    with open_archive(tmp_path / "back.sqlite") as back:
        counts = sidecar.restore(back, tmp_path / "e.wacz", max_size=10)
        assert counts["pages"] == 3 and counts["versions"] == 3
        assert back.pages_with_status("deleted") == [] and back.redirects() == []
        for page in back.pages_with_status("current", "unlisted"):
            assert back.version_html(back.newest_version(page.id))


def test_an_unknown_sidecar_format_is_refused(exported, tmp_path):
    _, _, wacz = exported

    def newer(name, data):
        if name == "sitepdf/site.json":
            return json.dumps({**json.loads(data), "format": 2}).encode()
        return data

    rezip(wacz, tmp_path / "newer.wacz", newer)
    with open_archive(tmp_path / "back.sqlite") as back:
        with pytest.raises(sidecar.UnknownFormat, match="2"):
            sidecar.restore(back, tmp_path / "newer.wacz", max_size=10)


def test_a_missing_body_is_reported(exported, tmp_path):
    from sitepdf.warcread import BadArchiveFile
    _, _, wacz = exported
    rezip(wacz, tmp_path / "hollow.wacz",
          lambda name, data: None if name.startswith("archive/") else data)
    with open_archive(tmp_path / "back.sqlite") as back:
        with pytest.raises(BadArchiveFile, match="bodies"):
            sidecar.restore(back, tmp_path / "hollow.wacz", max_size=10)


# a file that only claims to be this tool's export must not steer a later sync

def change_lines(table, edit):
    def change(name, data):
        if name != f"sitepdf/{table}.jsonl":
            return data
        rows = [json.loads(line) for line in data.splitlines()]
        return "".join(json.dumps(edit(row)) + "\n" for row in rows).encode()
    return change


def restore_changed(exported, tmp_path, change):
    _, _, wacz = exported
    rezip(wacz, tmp_path / "crafted.wacz", change)
    with open_archive(tmp_path / "back.sqlite") as back:
        sidecar.restore(back, tmp_path / "crafted.wacz", max_size=10)
        return [tuple(r) for r in back.db.execute("SELECT url, fetch_url, redirected_to FROM page")]


def test_an_address_to_fetch_outside_the_site_is_not_restored(exported, tmp_path):
    rows = restore_changed(exported, tmp_path, change_lines("pages", lambda r: {
        **r, "fetch_url": "http://169.254.169.254/latest/", "redirected_to": "file:///etc/passwd"}))
    assert rows and all(fetch is None and to is None for _, fetch, to in rows)


def test_a_page_outside_the_site_is_refused(exported, tmp_path):
    from sitepdf.warcread import BadArchiveFile
    with pytest.raises(BadArchiveFile, match="outside the site"):
        restore_changed(exported, tmp_path, change_lines("pages", lambda r: {
            **r, "url": r["url"].replace("https://e.com", "http://localhost:8080")}))


@pytest.mark.parametrize("field, value", [("profile", "no-such-profile"), ("origin", "elsewhere"),
                                           ("start_url", "file:///etc/passwd"),
                                           ("start_url", "https://other.example/")])
def test_site_settings_that_make_no_sense_are_refused(exported, tmp_path, field, value):
    from sitepdf.warcread import BadArchiveFile

    def change(name, data):
        if name != "sitepdf/site.json":
            return data
        head = json.loads(data)
        head["site"][field] = value
        return json.dumps(head).encode()

    with pytest.raises(BadArchiveFile, match=field):
        restore_changed(exported, tmp_path, change)


def test_a_body_larger_than_the_archive_can_hold_is_not_read(exported, tmp_path, monkeypatch):
    from sitepdf.warcread import BadArchiveFile
    monkeypatch.setattr(sidecar, "MAX_BODY", 5)
    with pytest.raises(BadArchiveFile, match="bodies"):
        restore_changed(exported, tmp_path, lambda name, data: data)


@pytest.mark.parametrize("address", [
    "https://e.com:x@169.254.169.254/latest/",     # the part before @ is a user name, not the host
    "https://e.com@localhost/",
    "https://user@e.com/docs/a",                   # credentials have no place in a stored address
])
def test_an_address_that_hides_its_host_is_not_restored(exported, tmp_path, address):
    rows = restore_changed(exported, tmp_path, change_lines("pages", lambda r: {
        **r, "fetch_url": address}))
    assert rows and all(fetch is None for _, fetch, _ in rows)


def test_a_site_host_that_is_not_a_plain_host_is_refused(exported, tmp_path):
    from sitepdf.warcread import BadArchiveFile

    def change(name, data):
        if name != "sitepdf/site.json":
            return data
        head = json.loads(data)
        head["site"].update(host="e.com:x@localhost", start_url="https://e.com:x@localhost/docs/")
        return json.dumps(head).encode()

    with pytest.raises(BadArchiveFile, match="start_url|host"):
        restore_changed(exported, tmp_path, change)


def test_a_backslash_in_the_host_part_is_not_restored(exported, tmp_path):
    rows = restore_changed(exported, tmp_path, change_lines("pages", lambda r: {
        **r, "fetch_url": "https://evil.example\\@e.com/docs/a"}))
    assert rows and all(fetch is None for _, fetch, _ in rows)
