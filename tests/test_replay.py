from pathlib import Path

import pytest

from sitepdf.archive import RecordedFile, open_archive
from sitepdf.replay import ReplayHandler, match_file


class FakeRequest:
    def __init__(self, url, main=False, resource_type=""):
        self.url = url
        self.main = main
        self.resource_type = resource_type


class FakeRoute:
    def __init__(self):
        self.fulfilled = None
        self.aborted = False

    def fulfill(self, **kwargs):
        self.fulfilled = kwargs

    def abort(self, *args):
        self.aborted = True


@pytest.fixture
def archive(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as a:
        yield a


def capture(archive, files):
    run = archive.start_run("sync")
    page = archive.ensure_page("https://e.com/docs/a")
    archive.save_capture(page.id, run, html=b"<html>A</html>", content_hash="a",
                               final_url="https://e.com/docs/a/", title="A",
                               files=files)
    return archive.newest_version(page.id)


def css(url, body=b"h1{}"):
    return RecordedFile(url, 200, {"content-type": "text/css"}, body)


def test_match_file_order(archive):
    version = capture(archive, [css("https://e.com/s.css?v=1")])
    files = archive.version_assets(version.id)
    assert match_file(archive, version, files, "https://e.com/s.css?v=1").url == \
        "https://e.com/s.css?v=1"
    # same file, different cache-buster
    assert match_file(archive, version, files, "https://e.com/s.css?v=9") is not None
    # not loaded by this version, but stored before it was captured
    archive.save_files([css("https://e.com/other.css")])
    archive.db.execute("UPDATE asset_version SET fetched_at='2000-01-01T00:00:00+00:00'"
                       " WHERE asset_id=(SELECT id FROM asset WHERE url=?)",
                       ("https://e.com/other.css",))
    archive.db.commit()
    assert match_file(archive, version, files, "https://e.com/other.css") is not None
    assert match_file(archive, version, files, "https://e.com/missing.js") is None


def test_replay_handler_serves_document_files_and_404s(archive):
    big = RecordedFile("https://e.com/v.mp4", 200, {"content-type": "video/mp4"},
                       None, skipped=True)
    version = capture(archive, [css("https://e.com/s.css"), big])
    handler = ReplayHandler(archive, version, lambda r: r.main)

    doc = FakeRoute()
    handler.handle(doc, FakeRequest("https://e.com/docs/a/", main=True))
    assert doc.fulfilled["status"] == 200 and doc.fulfilled["body"] == b"<html>A</html>"

    second = FakeRoute()
    handler.handle(second, FakeRequest("https://e.com/elsewhere", main=True))
    assert second.aborted

    style = FakeRoute()
    handler.handle(style, FakeRequest("https://e.com/s.css"))
    assert style.fulfilled == {"status": 200, "headers": {"content-type": "text/css"},
                               "body": b"h1{}"}

    for url in ("https://e.com/v.mp4", "https://e.com/missing.js"):
        route = FakeRoute()
        handler.handle(route, FakeRequest(url))
        assert route.fulfilled == {"status": 404, "body": b""}
    assert handler.misses == ["https://e.com/v.mp4", "https://e.com/missing.js"]


def test_handler_answers_404_when_blob_read_fails(archive, monkeypatch):
    version = capture(archive, [css("https://e.com/s.css")])
    handler = ReplayHandler(archive, version, lambda r: r.main)

    def broken(sha):
        raise OSError("blob unreadable")

    monkeypatch.setattr(archive, "get_blob", broken)
    route = FakeRoute()
    handler.handle(route, FakeRequest("https://e.com/s.css"))
    assert route.fulfilled == {"status": 404, "body": b""}
    assert handler.misses == ["https://e.com/s.css"]


def test_document_keeps_the_stored_content_type(archive):
    run = archive.start_run("sync")
    page = archive.ensure_page("https://e.com/docs/a")
    archive.save_capture(page.id, run, html=b"<html>A</html>", content_hash="a",
                         final_url="https://e.com/docs/a/", title="A", files=[],
                         content_type="text/html; charset=windows-1252")
    version = archive.newest_version(page.id)
    route = FakeRoute()
    ReplayHandler(archive, version, lambda r: r.main).handle(
        route, FakeRequest("https://e.com/docs/a/", main=True))
    assert route.fulfilled["headers"] == {
        "content-type": "text/html; charset=windows-1252"}


def test_document_without_content_type_is_utf8(archive):
    version = capture(archive, [])
    route = FakeRoute()
    ReplayHandler(archive, version, lambda r: r.main).handle(
        route, FakeRequest("https://e.com/docs/a/", main=True))
    assert route.fulfilled["headers"] == {"content-type": "text/html; charset=utf-8"}


def test_a_query_that_names_the_file_is_never_swapped_for_another(archive):
    # MediaWiki serves every script from load.php; serving the startup module in
    # place of a missing one made the page run startup again, forever
    startup = "https://e.com/load.php?lang=en&modules=startup&only=scripts&raw=1"
    version = capture(archive, [css(startup)])
    files = archive.version_assets(version.id)
    assert match_file(archive, version, files,
                      "https://e.com/load.php?lang=en&modules=ext.braze&skin=vector") is None
    assert match_file(archive, version, files, startup) is not None


@pytest.mark.parametrize("stored, asked", [
    ("https://e.com/s.css?v=1", "https://e.com/s.css?v=9"),
    ("https://e.com/s.css", "https://e.com/s.css?ver=6.4"),
    ("https://e.com/app.js?t=1&lang=en", "https://e.com/app.js?lang=en&t=2"),
    ("https://e.com/load.php?modules=jquery&version=3ozn9",
     "https://e.com/load.php?modules=jquery&version=abcde"),
])
def test_cache_buster_differences_still_match(archive, stored, asked):
    version = capture(archive, [css(stored)])
    files = archive.version_assets(version.id)
    assert match_file(archive, version, files, asked) is not None


def test_a_reload_of_the_page_is_served_again_a_few_times_only(archive):
    version = capture(archive, [])
    handler = ReplayHandler(archive, version, lambda r: r.main)
    url = "https://e.com/docs/a/"
    routes = [FakeRoute() for _ in range(4)]
    for route in routes:
        handler.handle(route, FakeRequest(url + "#top", main=True))
    assert [r.fulfilled is not None for r in routes] == [True, True, True, False]
    assert routes[3].aborted  # a page that keeps reloading is stopped
    assert handler.documents_served == 3

    elsewhere = FakeRoute()
    fresh = ReplayHandler(archive, version, lambda r: r.main)
    fresh.handle(FakeRoute(), FakeRequest(url, main=True))
    fresh.handle(elsewhere, FakeRequest("https://e.com/docs/b", main=True))
    assert elsewhere.aborted and fresh.documents_served == 1


def dated(archive):
    """Two versions of s.css a week apart, and a page captured just before the second."""
    from sitepdf.archive import new_record_id
    ids = {}
    with archive.db:
        for day, body in (("01", b"old"), ("08", b"new")):
            ids[body] = archive.add_file_version(
                "https://e.com/s.css", fetched_at=f"2026-11-{day}T10:00:05+00:00",
                status_code=200, headers=[["Content-Type", "text/css"]],
                sha256=archive._put_blob(body, "text/css"), record_id=new_record_id())
        page = archive.ensure_page("https://e.com/a")
        version_id = archive.add_page_version(
            page.id, None, captured_at="2026-11-08T10:00:00+00:00",
            html_sha256=archive._put_blob(b"<h1>a</h1>"), content_hash=None,
            final_url="https://e.com/a", title="A", content_type="text/html",
            request_url="https://e.com/a", status_code=200, headers=None,
            record_id=new_record_id())
    return archive.newest_version(page.id), version_id, ids


def test_an_imported_archive_answers_with_the_file_nearest_the_page(archive):
    version, _, _ = dated(archive)
    url = "https://e.com/s.css"
    assert archive.get_blob(match_file(archive, version, {}, url).sha256) == b"old"
    assert archive.get_blob(match_file(archive, version, {}, url, nearest=True).sha256) == b"new"


def test_a_pinned_file_still_wins_with_nearest(archive):
    version, version_id, ids = dated(archive)
    with archive.db:
        archive.pin(version_id, ids[b"old"], "https://e.com/s.css")
    files = archive.version_assets(version_id)
    row = match_file(archive, version, files, "https://e.com/s.css", nearest=True)
    assert archive.get_blob(row.sha256) == b"old"


def test_the_handler_passes_nearest_on(archive):
    version, _, _ = dated(archive)
    route = FakeRoute()
    ReplayHandler(archive, version, lambda request: False, nearest=True).handle(
        route, FakeRequest("https://e.com/s.css"))
    assert route.fulfilled["body"] == b"new"


def test_an_imported_page_that_another_page_embeds_is_served_to_it(archive):
    from sitepdf.archive import new_record_id
    version, _, _ = dated(archive)
    with archive.db:
        frame = archive.ensure_page("https://e.com/demo/frame.html")
        for day, body in (("01", b"<p>old frame</p>"), ("08", b"<p>new frame</p>")):
            archive.add_page_version(
                frame.id, None, captured_at=f"2026-11-{day}T10:00:01+00:00",
                html_sha256=archive._put_blob(body), content_hash=None,
                final_url="https://e.com/demo/frame.html", title="F",
                content_type="text/html; charset=utf-8",
                request_url="https://e.com/demo/frame.html", status_code=200, headers=None,
                record_id=new_record_id())
    route = FakeRoute()
    ReplayHandler(archive, version, lambda request: False, nearest=True).handle(
        route, FakeRequest("https://e.com/demo/frame.html"))
    assert route.fulfilled["status"] == 200 and route.fulfilled["body"] == b"<p>new frame</p>"
    assert route.fulfilled["headers"]["content-type"] == "text/html; charset=utf-8"
    route = FakeRoute()      # an archive made by sync keeps to its own rule
    ReplayHandler(archive, version, lambda request: False).handle(
        route, FakeRequest("https://e.com/demo/frame.html"))
    assert route.fulfilled["status"] == 404


def test_replay_handler_sets_cors_header_for_images_only(archive):
    img = RecordedFile("https://e.com/pic.png", 200,
                       {"content-type": "image/png",
                        "Access-Control-Allow-Origin": "https://other.example"},
                       b"\x89PNG")
    version = capture(archive, [css("https://e.com/s.css"), img])
    handler = ReplayHandler(archive, version, lambda r: r.main)

    pic_route = FakeRoute()
    handler.handle(pic_route, FakeRequest("https://e.com/pic.png", resource_type="image"))
    assert pic_route.fulfilled["headers"]["access-control-allow-origin"] == "*"
    assert "Access-Control-Allow-Origin" not in pic_route.fulfilled["headers"]

    css_route = FakeRoute()
    handler.handle(css_route, FakeRequest("https://e.com/s.css", resource_type="stylesheet"))
    assert "access-control-allow-origin" not in css_route.fulfilled["headers"]
