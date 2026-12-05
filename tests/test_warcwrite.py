from pathlib import Path

import pytest
from warcio.archiveiterator import ArchiveIterator

from sitepdf.archive import open_archive
from sitepdf.sidecar import select
from sitepdf.warcwrite import warc_date, write_warcs
from tests.interchange_fixture import A, CSS, LOGO, LOGO2, MISSING, make_archive


@pytest.fixture
def archive(tmp_path: Path):
    make_archive(tmp_path / "a.sqlite")
    with open_archive(tmp_path / "a.sqlite") as a:
        a.fill_record_ids()
        yield a


def records(written) -> list[dict]:
    out = []
    for path in written.paths:
        with open(path, "rb") as f:
            for rec in ArchiveIterator(f, check_digests=True):
                http = rec.http_headers
                body = rec.content_stream().read()
                out.append({
                    "type": rec.rec_type,
                    "url": rec.rec_headers.get_header("WARC-Target-URI"),
                    "date": rec.rec_headers.get_header("WARC-Date"),
                    "id": rec.rec_headers.get_header("WARC-Record-ID"),
                    "status": http.get_statuscode() if http else None,
                    "line": f"{http.protocol} {http.statusline}" if http else None,
                    "headers": [list(h) for h in http.headers] if http else [],
                    "body": body,
                    "refers": rec.rec_headers.get_header("WARC-Refers-To-Target-URI"),
                    "refers_date": rec.rec_headers.get_header("WARC-Refers-To-Date"),
                    "concurrent": rec.rec_headers.get_header("WARC-Concurrent-To"),
                    "digest_ok": rec.digest_checker.passed is not False})
    return out


def everything(archive, tmp_path, **kwargs):
    written = write_warcs(archive, tmp_path / "w", select(archive, latest=False),
                          software="sitepdf 0.1.0", **kwargs)
    return written, records(written)


def lower(headers) -> dict:
    return {name.lower(): value for name, value in headers}


def test_dates_are_utc_with_z():
    assert warc_date("2026-11-01T10:00:00+00:00") == "2026-11-01T10:00:00Z"
    assert warc_date("2026-11-01T12:00:00+02:00") == "2026-11-01T10:00:00Z"


def test_page_versions_files_and_the_redirect_become_responses(archive, tmp_path):
    written, recs = everything(archive, tmp_path)
    assert recs[0]["type"] == "warcinfo" and b"sitepdf 0.1.0" in recs[0]["body"]
    assert b"Bodies are stored decoded" in recs[0]["body"]
    assert all(r["digest_ok"] for r in recs)
    redirect = next(r for r in recs if r["url"] == "http://e.com/docs/a")
    assert (redirect["type"], redirect["status"], redirect["body"]) == ("response", "301", b"")
    assert redirect["line"] == "HTTP/1.1 301 Moved Permanently" or redirect["line"].startswith("301")
    assert redirect["date"] == "2026-11-01T10:00:00Z"
    newest = archive.newest_version(archive.get_page(A).id)
    page = next(r for r in recs if r["id"] == f"<{newest.record_id}>")
    assert page["type"] == "response" and page["url"] == newest.request_url == A
    assert page["date"] == warc_date(newest.captured_at)
    assert page["body"] == archive.get_blob(newest.html_sha256)
    names = [n.lower() for n, _ in page["headers"]]
    assert "content-encoding" not in names and "transfer-encoding" not in names
    assert lower(page["headers"])["content-length"] == str(len(page["body"]))
    assert lower(page["headers"])["etag"] == '"a2"'
    answers = [r for r in recs if r["type"] in ("response", "revisit")]
    assert written.responses + written.revisits == len(answers)
    assert written.requests == sum(r["type"] == "request" for r in recs)
    assert len(written.pages) == 5 and written.redirects == 1
    assert len({r["id"] for r in recs}) == len(recs)


def test_repeated_headers_are_written_in_order(archive, tmp_path):
    _, recs = everything(archive, tmp_path)
    logo = next(r for r in recs if r["url"] == LOGO)
    assert [v for n, v in logo["headers"] if n == "Link"] == ["<a>", "<b>"]
    assert "content-encoding" not in lower(logo["headers"])


def test_page_lines_name_each_page_version(archive, tmp_path):
    written, recs = everything(archive, tmp_path)
    by_id = {r["id"]: r for r in recs}
    for line in written.pages:
        rec = by_id[f"<urn:uuid:{line.id}>"]
        assert (line.url, line.ts) == (rec["url"], rec["date"])
    assert {line.title for line in written.pages} == {"A", "B", "Gone", "Ünï côdé"}
    assert any("ünï" in line.url or "%C3%BCn%C3%AF" in line.url for line in written.pages)


def test_a_request_record_follows_only_rows_that_have_request_headers(archive, tmp_path):
    _, recs = everything(archive, tmp_path)
    requests = [r for r in recs if r["type"] == "request"]
    answered = {r["concurrent"] for r in requests}
    old = archive.db.execute("SELECT record_id FROM page_version"
                             " WHERE request_headers_json IS NULL").fetchone()[0]
    assert f"<{old}>" not in answered and requests
    by_id = {r["id"]: r for r in recs}
    for r in requests:
        assert "host" in lower(r["headers"])
        assert r["line"].startswith("GET /") and r["line"].endswith("HTTP/1.1")
        assert by_id[r["concurrent"]]["url"] == r["url"]
        assert by_id[r["concurrent"]]["type"] in ("response", "revisit")
    again = records(write_warcs(archive, tmp_path / "again", select(archive, latest=False),
                                software="x"))
    assert [r["id"] for r in again if r["type"] == "request"] == [r["id"] for r in requests]


def test_an_old_page_version_gets_200_and_its_content_type(archive, tmp_path):
    _, recs = everything(archive, tmp_path)
    old = archive.db.execute("SELECT record_id, final_url FROM page_version"
                             " WHERE request_url IS NULL").fetchone()
    rec = next(r for r in recs if r["id"] == f"<{old[0]}>")
    assert "#" in old[1]
    assert rec["status"] == "200" and rec["url"] == old[1].split("#")[0]
    assert [n.lower() for n, _ in rec["headers"]] == ["content-type", "content-length"]


def test_an_old_file_row_writes_its_stored_headers(archive, tmp_path):
    _, recs = everything(archive, tmp_path)
    css = next(r for r in recs if r["url"] == CSS)
    assert lower(css["headers"])["content-type"] == "text/css"
    assert css["body"] == b"h1 { color: red }"
    assert sum(r["url"] == CSS for r in recs) == 1   # no request record: none was stored


def test_a_body_seen_before_is_a_revisit_even_at_another_url(archive, tmp_path):
    _, recs = everything(archive, tmp_path)
    second = next(r for r in recs if r["url"] == LOGO2 and r["type"] != "request")
    assert second["type"] == "revisit"
    assert (second["refers"], second["refers_date"]) == (LOGO, "2026-11-08T10:00:05Z")
    assert second["date"] == "2026-11-08T10:00:05Z"
    assert sum(r["url"] == LOGO and r["type"] == "response" for r in recs) == 1
    row = archive.newest_asset_version(LOGO2)
    assert second["id"] == f"<{row.record_id}>"


def test_files_without_a_body_get_no_record(archive, tmp_path):
    _, recs = everything(archive, tmp_path)
    assert MISSING not in {r["url"] for r in recs}


def test_files_roll_over_and_each_starts_with_warcinfo(archive, tmp_path):
    written, recs = everything(archive, tmp_path, roll_bytes=600)
    assert len(written.paths) > 1
    assert [p.name for p in written.paths][:2] == ["data-00000.warc.gz", "data-00001.warc.gz"]
    for path in written.paths:
        with open(path, "rb") as f:
            assert next(iter(ArchiveIterator(f))).rec_type == "warcinfo"
    one, _ = everything(archive, tmp_path / "one")
    assert written.responses == one.responses and written.revisits == one.revisits


def test_latest_writes_no_redirects_and_one_version_per_page(archive, tmp_path):
    written = write_warcs(archive, tmp_path / "w", select(archive, latest=True), software="x")
    assert written.redirects == 0 and len(written.pages) == 3
    urls = {r["url"] for r in records(written)}
    assert "https://e.com/docs/gone" not in urls and "https://e.com/docs/loose.json" not in urls


def test_each_body_is_read_once_however_often_it_is_used(archive, tmp_path, monkeypatch):
    reads: list[str] = []
    real = archive.get_blob
    monkeypatch.setattr(archive, "get_blob", lambda sha: (reads.append(sha), real(sha))[1])
    written = write_warcs(archive, tmp_path / "w", select(archive, latest=False), software="x")
    assert written.revisits >= 1
    assert len(reads) == len(set(reads)) == written.responses - written.redirects


def test_the_warcinfo_names_the_format_the_records_use(archive, tmp_path):
    written, recs = everything(archive, tmp_path)
    with open(written.paths[0], "rb") as f:
        version = next(iter(ArchiveIterator(f))).rec_headers.protocol
    assert f"format: WARC File Format {version.split('/')[1]}".encode() in recs[0]["body"]


NOTE = "converted from ZIM a.zim (zimit 3.1.3, 2026-10-30)"


def test_a_source_note_is_in_every_warcinfo(archive, tmp_path):
    _, recs = everything(archive, tmp_path, source=NOTE, roll_bytes=600)
    infos = [r for r in recs if r["type"] == "warcinfo"]
    assert len(infos) > 1 and all(f"source: {NOTE}".encode() in r["body"] for r in infos)


def test_without_a_source_note_the_warcinfo_has_none(archive, tmp_path):
    _, recs = everything(archive, tmp_path)
    assert b"source:" not in recs[0]["body"]
