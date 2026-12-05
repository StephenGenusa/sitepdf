from pathlib import Path

import pytest

from sitepdf.warcread import (BadArchiveFile, ListedPage, ReadStats, has_sidecar,
                              is_archive_file, listed_pages, read_records, stem)
from tests.warc_fixture import write_wacz_around, write_warc

D1, D2 = "2026-11-01T10:00:00Z", "2026-11-08T10:00:00Z"


def read(path, max_size=1000):
    stats = ReadStats()
    return list(read_records(path, max_size=max_size, stats=stats)), stats


def test_names():
    assert is_archive_file("a.WACZ") and is_archive_file("a.warc") and is_archive_file("a.warc.gz")
    assert not is_archive_file("a.txt") and not is_archive_file("https://e.com/x.warc/")
    assert not is_archive_file("https://e.com/x.warc")
    assert stem(Path("dir/talks.warc.gz")) == "talks" and stem(Path("t.wacz")) == "t"
    assert stem(Path("T.WARC")) == "T"


def test_a_response_is_decoded_and_dated_in_archive_form(tmp_path):
    write_warc(tmp_path / "a.warc.gz", [dict(url="https://e.com/a", date=D1, body=b"<p>hi</p>",
               encoding="gzip", id="urn:uuid:11111111-1111-4111-8111-111111111111",
               headers=[("Content-Type", "text/html"), ("Set-Cookie", "s=1")])])
    (rec,), stats = read(tmp_path / "a.warc.gz")
    assert rec.body == b"<p>hi</p>"
    assert rec.date == "2026-11-01T10:00:00+00:00"
    assert rec.record_id == "urn:uuid:11111111-1111-4111-8111-111111111111"
    assert rec.status == 200
    assert ["Set-Cookie", "s=1"] not in rec.headers and ["Content-Type", "text/html"] in rec.headers
    assert "content-encoding" not in {name.lower() for name, _ in rec.headers}
    assert stats.responses == 1


def test_a_date_with_fractions_or_an_offset_is_stored_in_utc_seconds(tmp_path):
    write_warc(tmp_path / "a.warc", [
        dict(url="https://e.com/a", date="2026-11-01T10:00:00.123456Z", body=b"a"),
        dict(url="https://e.com/b", date="2026-11-01T12:00:00+02:00", body=b"b")], gzip=False)
    recs, _ = read(tmp_path / "a.warc")
    assert [r.date for r in recs] == ["2026-11-01T10:00:00+00:00"] * 2


def test_brotli_and_chunked_bodies_are_decoded(tmp_path):
    text = b"<p>" + b"hello " * 400 + b"</p>"
    write_warc(tmp_path / "a.warc.gz", [
        dict(url="https://e.com/br", date=D1, body=text, encoding="br"),
        dict(url="https://e.com/chunked", date=D1, body=text, encoding="chunked")])
    recs, _ = read(tmp_path / "a.warc.gz", max_size=10_000)
    assert [r.body for r in recs] == [text, text]
    for rec in recs:
        names = {name.lower() for name, _ in rec.headers}
        assert not names & {"content-encoding", "transfer-encoding"}
    small = read(tmp_path / "a.warc.gz", max_size=100)[0][0]
    assert small.body is None and small.too_large


def test_a_revisit_gets_the_body_it_refers_to(tmp_path):
    write_warc(tmp_path / "a.warc", [
        dict(url="https://e.com/logo.png", date=D1, body=b"PNG", headers=[("Content-Type", "image/png")]),
        dict(url="https://cdn.e.com/logo.png", date=D2, type="revisit",
             refers=("https://e.com/logo.png", D1), headers=[("Content-Type", "image/png")])], gzip=False)
    recs, stats = read(tmp_path / "a.warc")
    assert [(r.url, r.body) for r in recs] == [("https://e.com/logo.png", b"PNG"),
                                               ("https://cdn.e.com/logo.png", b"PNG")]
    assert recs[1].date == "2026-11-08T10:00:00+00:00" and recs[0].sha256 == recs[1].sha256
    assert (stats.responses, stats.revisits) == (1, 1)


def test_a_revisit_is_found_by_its_digest_when_the_address_does_not_match(tmp_path):
    import base64
    import hashlib
    digest = "sha1:" + base64.b32encode(hashlib.sha1(b"PNG").digest()).decode()
    write_warc(tmp_path / "a.warc", [
        dict(url="https://e.com/logo.png", date=D1, body=b"PNG", headers=[("Content-Type", "image/png")]),
        dict(url="https://e.com/again.png", date=D2, type="revisit", digest=digest,
             refers=("https://e.com/elsewhere.png", D1))], gzip=False)
    recs, stats = read(tmp_path / "a.warc")
    assert [r.body for r in recs] == [b"PNG", b"PNG"] and stats.unresolved_revisits == 0


def test_a_revisit_with_nothing_to_refer_to_is_counted(tmp_path):
    write_warc(tmp_path / "a.warc.gz", [dict(url="https://e.com/x.png", date=D1, type="revisit",
               refers=("https://e.com/later.png", D2)),
               dict(url="https://e.com/later.png", date=D2, body=b"PNG")])
    recs, stats = read(tmp_path / "a.warc.gz")
    assert [r.url for r in recs] == ["https://e.com/later.png"] and stats.unresolved_revisits == 1


def test_bodies_go_through_the_callbacks_when_given(tmp_path):
    write_warc(tmp_path / "a.warc", [
        dict(url="https://e.com/logo.png", date=D1, body=b"PNG", headers=[("Content-Type", "image/png")]),
        dict(url="https://e.com/same.png", date=D1, body=b"PNG", headers=[("Content-Type", "image/png")]),
        dict(url="https://cdn.e.com/logo.png", date=D2, type="revisit",
             refers=("https://e.com/logo.png", D1))], gzip=False)
    store, calls = {}, []

    def remember(sha, body, content_type):
        calls.append(content_type)
        store[sha] = body

    recs = list(read_records(tmp_path / "a.warc", max_size=100, stats=ReadStats(),
                             remember=remember, recall=store.__getitem__))
    assert calls == ["image/png"] and recs[2].body == b"PNG"


def test_non_get_partial_and_other_records_are_counted_not_returned(tmp_path):
    write_warc(tmp_path / "a.warc.gz", [
        dict(url="https://e.com/api", date=D1, method="POST", body=b"{}"),
        dict(url="https://e.com/v.mp4", date=D1, status=206, body=b"xx"),
        dict(url="dns:e.com", date=D1, body=b"x"),
        dict(url="https://e.com/a", date=D1, body=b"<p>a</p>")])
    recs, stats = read(tmp_path / "a.warc.gz")
    assert [r.url for r in recs] == ["https://e.com/a"]
    assert (stats.non_get, stats.partial, stats.not_http) == (1, 1, 1)


def test_a_body_over_the_limit_is_marked_not_kept(tmp_path):
    write_warc(tmp_path / "a.warc.gz", [dict(url="https://e.com/big.bin", date=D1, body=b"x" * 50)])
    (rec,), _ = read(tmp_path / "a.warc.gz", max_size=10)
    assert rec.body is None and rec.too_large


def test_a_wacz_is_read_in_file_order_and_lists_its_pages(tmp_path):
    write_warc(tmp_path / "b.warc.gz", [dict(url="https://e.com/b", date=D2, body=b"b")])
    write_warc(tmp_path / "a.warc.gz", [dict(url="https://e.com/a", date=D1, body=b"a")])
    write_wacz_around(tmp_path / "s.wacz", [tmp_path / "b.warc.gz", tmp_path / "a.warc.gz"],
                      pages=[dict(url="https://e.com/a", title="Á", ts=D1), dict(url="https://e.com/b")])
    recs, _ = read(tmp_path / "s.wacz")
    assert [r.url for r in recs] == ["https://e.com/a", "https://e.com/b"]
    assert listed_pages(tmp_path / "s.wacz") == [ListedPage("https://e.com/a", "Á", D1),
                                                 ListedPage("https://e.com/b", None, None)]
    assert listed_pages(tmp_path / "a.warc.gz") is None
    assert not has_sidecar(tmp_path / "s.wacz")


def test_a_truncated_file_raises_with_its_name(tmp_path):
    import os
    write_warc(tmp_path / "a.warc.gz", [dict(url="https://e.com/a", date=D1, body=os.urandom(5000))])
    data = (tmp_path / "a.warc.gz").read_bytes()
    (tmp_path / "cut.warc.gz").write_bytes(data[: len(data) // 2])
    with pytest.raises(BadArchiveFile, match="cut.warc.gz"):
        read(tmp_path / "cut.warc.gz", max_size=10_000)
    write_warc(tmp_path / "p.warc", [dict(url="https://e.com/a", date=D1, body=b"x" * 5000)], gzip=False)
    plain = (tmp_path / "p.warc").read_bytes()
    (tmp_path / "short.warc").write_bytes(plain[: len(plain) // 2])
    with pytest.raises(BadArchiveFile, match="short.warc"):
        read(tmp_path / "short.warc", max_size=10_000)
    (tmp_path / "junk.wacz").write_bytes(b"not a zip")
    with pytest.raises(BadArchiveFile, match="junk.wacz"):
        read(tmp_path / "junk.wacz")
    with pytest.raises(BadArchiveFile, match="junk.wacz"):
        listed_pages(tmp_path / "junk.wacz")


def test_an_overlong_line_in_the_page_list_is_skipped_not_loaded(tmp_path, monkeypatch):
    from sitepdf import warcread
    monkeypatch.setattr(warcread, "MAX_PAGE_LINE", 200)
    write_warc(tmp_path / "a.warc.gz", [dict(url="https://e.com/a", date=D1, body=b"a")])
    write_wacz_around(tmp_path / "s.wacz", [tmp_path / "a.warc.gz"], pages=[
        dict(url="https://e.com/a"), dict(url="https://e.com/long", text="x" * 1000),
        dict(url="https://e.com/b")])
    assert [p.url for p in listed_pages(tmp_path / "s.wacz")] == ["https://e.com/a", "https://e.com/b"]


def test_a_page_list_with_too_many_pages_is_refused(tmp_path, monkeypatch):
    from sitepdf import warcread
    monkeypatch.setattr(warcread, "MAX_LISTED_PAGES", 2)
    write_warc(tmp_path / "a.warc.gz", [dict(url="https://e.com/a", date=D1, body=b"a")])
    write_wacz_around(tmp_path / "s.wacz", [tmp_path / "a.warc.gz"],
                      pages=[dict(url=f"https://e.com/{n}") for n in range(3)])
    with pytest.raises(BadArchiveFile, match="s.wacz lists more than 2 pages"):
        listed_pages(tmp_path / "s.wacz")


def test_a_zim_file_is_an_archive_file():
    from pathlib import Path

    from sitepdf.warcread import is_archive_file, stem
    assert is_archive_file("gobyexample.com_en_all_2026-10.zim")
    assert stem(Path("a/gobyexample.com_en_all_2026-10.zim")) == "gobyexample.com_en_all_2026-10"
