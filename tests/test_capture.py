from datetime import datetime, timedelta, timezone

import pytest

from sitepdf.archive import AssetVersionRow, PageRow
from sitepdf.capture import Capturer, PageRecorder
from sitepdf.changes import content_hash

NOW = datetime(2026, 10, 14, 12, 0, tzinfo=timezone.utc)
DOC = "https://e.com/docs/a"
HTML = b"<html><body><main><p>Hello</p></main></body></html>"


class FakeResponse:
    def __init__(self, status: int, headers: dict | None = None, body: bytes = b"",
                 headers_array: list | None = None):
        self.status = status
        self.headers = headers or {}
        self._body = body
        if headers_array is not None:
            self.headers_array = headers_array

    def body(self) -> bytes:
        self.body_read = True
        return self._body

    def dispose(self) -> None:
        self.disposed = True


class FakeRequest:
    def __init__(self, url: str, main: bool = False, method: str = "GET",
                 resource_type: str = "other"):
        self.url = url
        self.main = main
        self.method = method
        self.resource_type = resource_type
        self.headers = {"user-agent": "test"}


class FakeRoute:
    def __init__(self, response: FakeResponse | None = None, error=None):
        self.response = response
        self.error = error
        self.fetch_kwargs = None
        self.fulfilled = None
        self.aborted = False
        self.continued = False

    def continue_(self, **kwargs):
        self.continued = True

    def fetch(self, **kwargs):
        self.fetch_kwargs = kwargs
        if self.error is not None:
            raise self.error
        return self.response

    def fulfill(self, **kwargs):
        self.fulfilled = kwargs

    def abort(self, *args):
        self.aborted = True


def stored_page(etag=None, last_modified=None, check_hash=None) -> PageRow:
    return PageRow(id=1, url=DOC, fetch_url=None, status="current", first_seen="x",
                   last_seen=None, last_checked=None, deleted_at=None,
                   redirected_to=None, etag=etag, last_modified=last_modified,
                   check_hash=check_hash, last_error=None)


def recorder(stored=None, selector="main", full=False, lookup=None, blobs=None,
             max_size=1000, pause=None, keep_user_agent=True) -> PageRecorder:
    return PageRecorder(is_main_document=lambda request: request.main,
                        stored=stored, selector=selector, full=full,
                        lookup=lookup or (lambda url: None),
                        read_blob=(blobs or {}).__getitem__, now=NOW,
                        max_age=timedelta(days=7), max_size=max_size,
                        keep_user_agent=keep_user_agent,
                        **({"pause": pause} if pause else {}))


def load_document(rec: PageRecorder, response: FakeResponse) -> FakeRoute:
    route = FakeRoute(response)
    rec.handle(route, FakeRequest(DOC, main=True))
    return route


def test_conditional_headers_are_sent_and_304_stops_the_visit():
    rec = recorder(stored_page(etag='"v1"', last_modified="Mon, 01 Sep 2026"))
    route = load_document(rec, FakeResponse(304))
    assert route.fetch_kwargs["headers"]["if-none-match"] == '"v1"'
    assert route.fetch_kwargs["headers"]["if-modified-since"] == "Mon, 01 Sep 2026"
    assert route.fetch_kwargs["max_redirects"] == 0
    assert route.aborted and rec.outcome == "unchanged"


def test_unchanged_html_stops_before_any_file_is_requested():
    rec = recorder(stored_page(check_hash=content_hash(HTML.decode(), "main")))
    route = load_document(rec, FakeResponse(200, {"etag": '"v2"'}, HTML))
    assert route.aborted and rec.outcome == "unchanged"
    assert rec.document.body == HTML and rec.document.headers["etag"] == '"v2"'
    file_route = FakeRoute(FakeResponse(200, {}, b"css"))
    rec.handle(file_route, FakeRequest("https://e.com/s.css"))
    assert file_route.aborted and file_route.fetch_kwargs is None


def test_changed_page_is_handed_to_browser_without_encoding_header():
    rec = recorder(stored_page(check_hash="old"))
    route = load_document(rec, FakeResponse(
        200, {"content-type": "text/html", "content-encoding": "gzip"}, HTML))
    assert rec.outcome == "loaded" and not route.aborted
    assert route.fulfilled["status"] == 200 and route.fulfilled["body"] == HTML
    assert route.fulfilled["headers"] == {"content-type": "text/html"}
    assert rec.check_hash == content_hash(HTML.decode(), "main")


def test_full_visit_skips_conditional_headers_and_the_unchanged_shortcut():
    rec = recorder(stored_page(etag='"v1"', check_hash=content_hash(HTML.decode(), "main")),
                   full=True)
    route = load_document(rec, FakeResponse(200, {}, HTML))
    assert "if-none-match" not in route.fetch_kwargs["headers"]
    assert rec.outcome == "loaded"


def test_without_a_selector_the_page_always_loads():
    rec = recorder(stored_page(etag='"v1"', check_hash="anything"), selector=None)
    route = load_document(rec, FakeResponse(200, {}, HTML))
    assert route.fetch_kwargs["headers"]["if-none-match"] == '"v1"'
    assert rec.outcome == "loaded"


def test_redirect_gone_and_errors():
    rec = recorder()
    load_document(rec, FakeResponse(301, {"location": "/docs/a/"}))
    assert rec.outcome == "redirect" and rec.redirect_to == "https://e.com/docs/a/"

    rec = recorder()
    load_document(rec, FakeResponse(404))
    assert rec.outcome == "gone"

    rec = recorder()
    route = load_document(rec, FakeResponse(503))
    assert rec.outcome == "error" and rec.error == "HTTP 503" and route.aborted

    rec = recorder()
    route = FakeRoute(error=RuntimeError("connection reset"))
    rec.handle(route, FakeRequest(DOC, main=True))
    assert rec.outcome == "error" and "connection reset" in rec.error and route.aborted


def test_second_main_document_request_is_blocked():
    rec = recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    second = FakeRoute(FakeResponse(200, {}, b"<html>other</html>"))
    rec.handle(second, FakeRequest("https://e.com/docs/other", main=True))
    assert second.aborted and second.fetch_kwargs is None
    assert rec.document.url == DOC
    assert rec.navigated_to == "https://e.com/docs/other"  # a script redirect


def test_navigating_to_the_same_page_again_is_not_a_redirect():
    rec = recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    again = FakeRoute(FakeResponse(200, {}, HTML))
    rec.handle(again, FakeRequest(DOC + "/#intro", main=True))
    assert again.aborted and rec.navigated_to is None


def test_files_are_fetched_once_and_recorded():
    rec = recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    route = FakeRoute(FakeResponse(
        200, {"content-type": "text/css", "content-encoding": "br"}, b"h1{}"))
    rec.handle(route, FakeRequest("https://e.com/s.css"))
    assert route.fulfilled == {"status": 200, "headers": {"content-type": "text/css"},
                               "body": b"h1{}"}
    [f] = rec.files
    assert (f.url, f.status, f.body, f.headers) == (
        "https://e.com/s.css", 200, b"h1{}", {"content-type": "text/css"})
    assert f.reused_version_id is None and not f.skipped


def test_reusable_file_is_served_from_the_archive():
    url = "https://e.com/assets/main.a1b2c3d4.js"
    stored = AssetVersionRow(id=7, url=url, fetched_at="2025-01-01T00:00:00+00:00",
                             checked_at="2025-01-01T00:00:00+00:00", sha256="s1",
                             content_type="text/javascript", status_code=200,
                             headers={"content-type": "text/javascript"}, etag=None,
                             last_modified=None, skipped=False)
    rec = recorder(lookup=lambda u: stored if u == url else None, blobs={"s1": b"js"})
    load_document(rec, FakeResponse(200, {}, HTML))
    route = FakeRoute(FakeResponse(200, {}, b"network copy"))
    rec.handle(route, FakeRequest(url))
    assert route.fetch_kwargs is None
    assert route.fulfilled == {"status": 200,
                               "headers": {"content-type": "text/javascript"},
                               "body": b"js"}
    assert rec.files[0].reused_version_id == 7


def test_large_file_of_undeclared_size_is_skipped_and_not_passed_to_the_browser():
    # no content-length, so the size is only known once the body is read
    rec = recorder(max_size=5)
    load_document(rec, FakeResponse(200, {}, HTML))
    route = FakeRoute(FakeResponse(200, {"content-type": "video/mp4"}, b"0123456789"))
    rec.handle(route, FakeRequest("https://e.com/v.mp4"))
    assert route.aborted and route.fulfilled is None
    f = rec.files[0]
    assert f.skipped and f.body is None and f.status == 200


def test_file_declared_too_large_is_skipped_without_reading_its_body():
    # a 186 MB GIF read in full and passed back to the browser killed
    # Playwright's driver, so the declared size is checked first
    rec = recorder(max_size=5)
    load_document(rec, FakeResponse(200, {}, HTML))
    resp = FakeResponse(200, {"content-type": "image/gif", "content-length": "10"},
                        b"0123456789")
    route = FakeRoute(resp)
    rec.handle(route, FakeRequest("https://e.com/demo.gif"))
    assert not getattr(resp, "body_read", False)
    assert getattr(resp, "disposed", False)
    assert route.aborted and route.fulfilled is None
    f = rec.files[0]
    assert f.skipped and f.body is None and f.status == 200


def test_failed_file_is_recorded_with_status_zero():
    rec = recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    route = FakeRoute(error=RuntimeError("timeout"))
    rec.handle(route, FakeRequest("https://e.com/s.css"))
    assert route.aborted
    assert (rec.files[0].status, rec.files[0].body) == (0, None)


def test_range_header_is_not_forwarded_to_the_file_fetch():
    rec = recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    request = FakeRequest("https://e.com/v.mp4")
    request.headers["range"] = "bytes=0-"
    route = FakeRoute(FakeResponse(200, {}, b"full"))
    rec.handle(route, request)
    assert not any(k.lower() == "range" for k in route.fetch_kwargs["headers"])
    assert route.fetch_kwargs["headers"]["user-agent"] == "test"


def test_conditional_headers_are_not_forwarded_to_the_file_fetch():
    # the browser revalidates its own cache; a 304 would be stored as an empty file
    rec = recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    request = FakeRequest("https://e.com/app.js")
    request.headers["if-none-match"] = '"abc"'
    request.headers["If-Modified-Since"] = "Wed, 01 Jan 2025 00:00:00 GMT"
    request.headers["if-match"] = '"abc"'
    request.headers["If-Unmodified-Since"] = "Wed, 01 Jan 2025 00:00:00 GMT"
    request.headers["if-range"] = '"abc"'
    route = FakeRoute(FakeResponse(200, {}, b"full"))
    rec.handle(route, request)
    sent = {k.lower() for k in route.fetch_kwargs["headers"]}
    assert not sent & {"if-none-match", "if-modified-since", "if-match",
                       "if-unmodified-since", "if-range"}
    assert route.fetch_kwargs["headers"]["user-agent"] == "test"


@pytest.mark.parametrize("status", [304, 301])
def test_redirect_or_304_file_response_is_never_recorded(status):
    rec = recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    route = FakeRoute(FakeResponse(status, {}, b""))
    rec.handle(route, FakeRequest("https://e.com/app.js"))
    assert route.aborted
    assert (rec.files[0].status, rec.files[0].body) == (0, None)


def test_read_blob_failure_aborts_the_file_and_records_status_zero():
    url = "https://e.com/assets/main.a1b2c3d4.js"
    stored = AssetVersionRow(id=7, url=url, fetched_at="2025-01-01T00:00:00+00:00",
                             checked_at="2025-01-01T00:00:00+00:00", sha256="missing",
                             content_type="text/javascript", status_code=200,
                             headers={"content-type": "text/javascript"}, etag=None,
                             last_modified=None, skipped=False)
    rec = recorder(lookup=lambda u: stored, blobs={})  # read_blob raises KeyError
    load_document(rec, FakeResponse(200, {}, HTML))
    route = FakeRoute(FakeResponse(200, {}, b"network copy"))
    rec.handle(route, FakeRequest(url))
    assert route.aborted and route.fulfilled is None
    assert (rec.files[0].status, rec.files[0].body) == (0, None)


class ExplodingFulfillRoute(FakeRoute):
    def fulfill(self, **kwargs):
        raise RuntimeError("boom")


def test_fulfill_failure_on_the_document_ends_the_visit_as_error():
    rec = recorder()
    route = ExplodingFulfillRoute(FakeResponse(200, {}, HTML))
    rec.handle(route, FakeRequest(DOC, main=True))
    assert rec.outcome == "error" and rec.error == "boom"
    assert route.aborted


@pytest.mark.parametrize("method,resource_type", [("POST", "fetch"), ("GET", "ping")])
def test_non_get_and_beacon_requests_go_online_and_are_not_recorded(method,
                                                                    resource_type):
    rec = recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    route = FakeRoute(FakeResponse(200, {}, b"ok"))
    rec.handle(route, FakeRequest("https://e.com/api/track", method=method,
                                  resource_type=resource_type))
    assert route.continued
    assert route.fetch_kwargs is None and route.fulfilled is None
    assert rec.files == []


# --- Capturer.visit with a fake Playwright page ---

SERVER_HTML = (b"<html><head><title>T</title></head><body><h1>Served</h1>"
               b"<a href='/docs/b'>b</a><p>served text</p></body></html>")
RENDERED_HTML = ("<html><body><h1>Rendered</h1><a href='/docs/c'>c</a>"
                 "<p>rendered text</p></body></html>")


class NavRequest:
    def __init__(self, url, frame, navigation):
        self.url = url
        self.frame = frame
        self._navigation = navigation
        self.method = "GET"
        self.resource_type = "document" if navigation else "stylesheet"
        self.headers = {"user-agent": "test"}

    def is_navigation_request(self):
        return self._navigation


class FakePage:
    def __init__(self, fail_on_scroll=False):
        self.main_frame = object()
        self.url = DOC
        self.handler = None
        self.fail_on_scroll = fail_on_scroll

    def route(self, pattern, handler):
        self.handler = handler

    def goto(self, url, **kwargs):
        self.handler(FakeRoute(FakeResponse(200, {"etag": '"e1"'}, SERVER_HTML)),
                     NavRequest(url, self.main_frame, True))
        self.handler(FakeRoute(FakeResponse(200, {"content-type": "text/css"},
                                            b"h1{}")),
                     NavRequest("https://e.com/s.css", self.main_frame, False))

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, script):
        if self.fail_on_scroll:
            raise RuntimeError("Execution context was destroyed\nmore detail")

    def content(self):
        return RENDERED_HTML

    def unroute_all(self, **kwargs):
        pass

    def close(self):
        pass


class FakeContext:
    def __init__(self, page):
        self.page = page

    def new_page(self):
        return self.page


class FakeArchive:
    def newest_asset_version(self, url):
        return None

    def get_blob(self, sha):
        raise KeyError(sha)


def capturer(page):
    from sitepdf.capture import Capturer
    return Capturer(FakeContext(page), FakeArchive(), max_age=timedelta(days=7),
                    max_size=1000, idle_ms=10, settle_ms=0)


def test_recorder_check_hash_falls_back_to_the_body():
    body = b"<html><body><p>no main here</p></body></html>"
    stored = stored_page(check_hash=content_hash(body.decode(), "body"))
    rec = recorder(stored, selector="main")
    route = load_document(rec, FakeResponse(200, {}, body))
    assert rec.outcome == "unchanged" and route.aborted


def test_failure_after_load_keeps_the_page_as_served(capsys):
    from sitepdf.profiles.docusaurus import DOCUSAURUS
    result = capturer(FakePage(fail_on_scroll=True)).visit(DOC, None,
                                                           profile=DOCUSAURUS)
    assert result.outcome == "loaded"
    assert result.server_html == SERVER_HTML
    assert result.etag == '"e1"'
    assert [f.url for f in result.files] == ["https://e.com/s.css"]
    assert result.title == "Served"
    assert result.links == ["https://e.com/docs/b"]
    assert "Execution context was destroyed" in result.error
    # no <article>: the hashes fall back to the whole body instead of None
    assert result.content_hash == content_hash(SERVER_HTML.decode(), "body")
    assert result.check_hash == content_hash(SERVER_HTML.decode(), "body")
    assert "warning" in capsys.readouterr().out


class ScriptRedirectPage(FakePage):
    """A page whose script sends the browser elsewhere, e.g. a Quarto alias stub."""

    def goto(self, url, **kwargs):
        super().goto(url, **kwargs)
        self.handler(FakeRoute(FakeResponse(200, {}, b"<html>target</html>")),
                     NavRequest("https://e.com/index.html", self.main_frame, True))
        self.url = "chrome-error://chromewebdata/"


def test_a_script_redirect_is_reported_as_a_redirect():
    from sitepdf.profiles.docusaurus import DOCUSAURUS
    result = capturer(ScriptRedirectPage()).visit(DOC, None, profile=DOCUSAURUS)
    assert result.outcome == "redirect"
    assert result.redirect_to == "https://e.com/index.html"
    assert result.final_url is None and result.files == []


def test_page_without_the_content_selector_still_gets_hashes():
    from sitepdf.profiles.docusaurus import DOCUSAURUS
    result = capturer(FakePage()).visit(DOC, None, profile=DOCUSAURUS)
    assert result.outcome == "loaded" and result.error == ""
    assert result.content_hash == content_hash(RENDERED_HTML, "body")
    assert result.check_hash == content_hash(SERVER_HTML.decode(), "body")
    assert result.title == "Rendered"
    assert result.links == ["https://e.com/docs/c"]


def test_a_page_with_no_links_and_little_text_looks_like_a_bot_check():
    from sitepdf.capture import VisitResult, looks_like_bot_check
    check = b"""<html><head><title>Client Challenge</title>
    <link href="/_fs/styles.css" rel="stylesheet"></head><body><noscript>Enable JavaScript.</noscript>
    <script src="/_fs/check.js"></script></body></html>"""
    real = ("<html><body><h1>Wiki</h1>" + "".join(
        f'<a href="/Page_{i}">Page {i}</a>' for i in range(20)) + "</body></html>").encode()
    offsite = b'<html><body><p>Hi</p><a href="https://other.com/x">x</a></body></html>'
    url = "https://wiki.example/Main"
    assert looks_like_bot_check(VisitResult("loaded", url, server_html=check))
    assert looks_like_bot_check(VisitResult("loaded", url, server_html=offsite))
    assert not looks_like_bot_check(VisitResult("loaded", url, server_html=real))
    assert not looks_like_bot_check(VisitResult("error", url))


class ErrorPage(FakePage):
    """The tab ended on Chrome's own error page, e.g. after an aborted reload."""

    def content(self):
        self.url = "chrome-error://chromewebdata/"
        return "<html><body>This site can't be reached</body></html>"


def test_chrome_error_page_is_an_error_not_a_new_version():
    from sitepdf.profiles.docusaurus import DOCUSAURUS
    result = capturer(ErrorPage()).visit(DOC, None, profile=DOCUSAURUS)
    assert result.outcome == "error"
    assert "error page" in result.error


def test_a_check_page_that_reloaded_into_the_error_page_still_looks_like_a_bot_check():
    # the check page's reload is blocked, so the tab ends on Chrome's error page
    from sitepdf.capture import BROWSER_ERROR_PAGE, VisitResult, looks_like_bot_check
    check = b"<html><head><title>Client Challenge</title></head><body><script></script></body></html>"
    result = VisitResult("error", "https://wiki.example/Main", error=BROWSER_ERROR_PAGE,
                         server_html=check)
    assert looks_like_bot_check(result)
    assert not looks_like_bot_check(VisitResult("error", "https://wiki.example/Main",
                                                error="timeout", server_html=check))


def test_the_error_page_result_keeps_what_the_server_sent():
    from sitepdf.profiles.docusaurus import DOCUSAURUS
    result = capturer(ErrorPage()).visit(DOC, None, profile=DOCUSAURUS)
    assert result.server_html == SERVER_HTML


@pytest.mark.parametrize("status", [429, 503])
def test_too_many_requests_records_how_long_to_wait(status):
    rec = recorder()
    route = load_document(rec, FakeResponse(status, {"retry-after": "7"}))
    assert rec.outcome == "error" and rec.error == f"HTTP {status}"
    assert rec.retry_after == 7.0 and route.aborted


def test_retry_after_as_seconds_or_a_date():
    from sitepdf.capture import parse_retry_after
    assert parse_retry_after("120", NOW) == 120.0
    assert parse_retry_after("Wed, 14 Oct 2026 12:00:30 GMT", NOW) == 30.0
    assert parse_retry_after("Wed, 14 Oct 2026 11:00:00 GMT", NOW) == 0.0  # already past
    assert parse_retry_after("soon", NOW) is None
    assert parse_retry_after(None, NOW) is None


def test_a_429_without_retry_after_leaves_the_wait_to_the_sync():
    rec = recorder()
    load_document(rec, FakeResponse(429, {}))
    assert rec.outcome == "error" and rec.retry_after is None


class SequenceRoute(FakeRoute):
    """A FakeRoute whose fetch gives the next response of a list each time."""

    def __init__(self, responses: list):
        super().__init__()
        self.responses = list(responses)
        self.fetches = 0

    def fetch(self, **kwargs):
        self.fetches += 1
        return self.responses.pop(0)


def waiting_recorder() -> tuple[list, PageRecorder]:
    """A recorder whose waits are listed, not slept, and move its clock on."""
    waits, clock = [], [0.0]

    def pause(seconds: float) -> None:
        waits.append(seconds)
        clock[0] += seconds

    rec = recorder(pause=pause)
    rec.clock = lambda: clock[0]
    return waits, rec


def test_the_waits_of_one_visit_have_a_limit_and_later_files_fail_at_once():
    # 27 pictures refused on one page each waited in turn, the visit passed the
    # watchdog's 5 minutes, and the whole sync ended
    from sitepdf.capture import FILE_WAIT_BUDGET
    waits, rec = waiting_recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    routes = [SequenceRoute([refused("30")] * 4) for _ in range(5)]
    for i, route in enumerate(routes):
        rec.handle(route, FakeRequest(f"https://img.e.com/{i}.png"))
    assert sum(waits) <= FILE_WAIT_BUDGET
    assert waits == [30.0, 30.0, 30.0, 30.0]
    assert [r.fetches for r in routes] == [4, 2, 1, 1, 1]
    assert [f.status for f in rec.files] == [0, 0, 0, 0, 0]


def refused(retry_after: str | None = "10", status: int = 429) -> FakeResponse:
    headers = {"content-type": "text/html"}
    if retry_after is not None:
        headers["retry-after"] = retry_after
    return FakeResponse(status, headers, b"Too many requests")


def test_a_refused_file_is_asked_for_again_after_the_wait():
    waits, rec = waiting_recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    route = SequenceRoute([refused("10"),
                           FakeResponse(200, {"content-type": "image/png"}, b"png")])
    rec.handle(route, FakeRequest("https://e.com/a.png"))
    assert waits == [10.0] and route.fetches == 2
    assert route.fulfilled == {"status": 200, "headers": {"content-type": "image/png"},
                               "body": b"png"}
    [f] = rec.files
    assert (f.status, f.body) == (200, b"png")


def test_a_file_refused_every_time_is_a_failed_file_not_a_stored_one():
    waits, rec = waiting_recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    route = SequenceRoute([refused("1"), refused("20"), refused("900"), refused("1")])
    rec.handle(route, FakeRequest("https://e.com/a.png"))
    # each wait is at least the tool's own, and never longer than the limit
    assert waits == [2.0, 20.0, 30.0] and route.fetches == 4
    assert route.aborted and route.fulfilled is None
    [f] = rec.files
    assert (f.status, f.body, f.skipped) == (0, None, False)


def test_a_refusal_without_retry_after_waits_the_tools_own_time():
    waits, rec = waiting_recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    route = SequenceRoute([refused(None), refused(None),
                           FakeResponse(200, {"content-type": "image/png"}, b"png")])
    rec.handle(route, FakeRequest("https://e.com/a.png"))
    assert waits == [2.0, 5.0] and rec.files[0].status == 200


def test_a_503_that_names_a_wait_is_a_refusal_and_a_plain_503_is_not():
    waits, rec = waiting_recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    busy = SequenceRoute([refused("3", status=503),
                          FakeResponse(200, {"content-type": "image/png"}, b"png")])
    rec.handle(busy, FakeRequest("https://e.com/a.png"))
    broken = SequenceRoute([refused(None, status=503)])
    rec.handle(broken, FakeRequest("https://e.com/b.png"))
    assert waits == [3.0] and broken.fetches == 1
    assert [f.status for f in rec.files] == [200, 503]


def test_the_document_keeps_its_headers_and_the_request_headers():
    rec = recorder(stored=stored_page(etag='"e1"'))
    response = FakeResponse(200, {"content-type": "text/html", "set-cookie": "s=1"}, HTML,
                            headers_array=[{"name": "Content-Type", "value": "text/html"},
                                           {"name": "Set-Cookie", "value": "s=1"}])
    request = FakeRequest(DOC, main=True)
    request.headers = {"user-agent": "test", "cookie": "c=1"}
    rec.handle(FakeRoute(response), request)
    assert rec.outcome == "loaded"
    assert rec.document.raw_headers == [["Content-Type", "text/html"]]
    assert rec.document.request_headers == [["user-agent", "test"],
                                            ["if-none-match", '"e1"']]
    assert rec.document.headers["content-type"] == "text/html"


def test_a_document_redirect_keeps_its_status_and_headers():
    rec = recorder()
    load_document(rec, FakeResponse(301, {"location": "/docs/b"}))
    assert (rec.outcome, rec.redirect_status) == ("redirect", 301)
    assert rec.redirect_headers == [["location", "/docs/b"]]
    assert rec.redirect_to == "https://e.com/docs/b"


def test_a_file_keeps_its_headers_as_sent_and_the_request_headers():
    rec = recorder()
    load_document(rec, FakeResponse(200, {}, HTML))
    request = FakeRequest("https://e.com/s.css")
    request.headers = {"user-agent": "test", "range": "bytes=0-", "authorization": "x"}
    rec.handle(FakeRoute(FakeResponse(200, {"content-type": "text/css",
                                            "content-encoding": "gzip"}, b"h1{}")), request)
    f = rec.files[-1]
    assert f.headers == {"content-type": "text/css"}
    assert f.raw_headers == [["content-type", "text/css"], ["content-encoding", "gzip"]]
    assert f.request_headers == [["user-agent", "test"]]


def test_a_skipped_file_keeps_its_headers_too():
    rec = recorder(max_size=3)
    load_document(rec, FakeResponse(200, {}, HTML))
    rec.handle(FakeRoute(FakeResponse(200, {"content-length": "50"}, b"x" * 50)),
               FakeRequest("https://e.com/big.bin"))
    f = rec.files[-1]
    assert f.skipped and f.raw_headers == [["content-length", "50"]]
    assert f.request_headers == [["user-agent", "test"]]


def test_a_custom_user_agent_is_not_recorded():
    rec = recorder(keep_user_agent=False)
    load_document(rec, FakeResponse(200, {"content-type": "text/html"}, HTML))
    assert rec.document.request_headers == []
    rec.handle(FakeRoute(FakeResponse(200, {}, b"h1{}")), FakeRequest("https://e.com/s.css"))
    assert rec.files[-1].request_headers == []


def test_the_capturer_passes_on_whether_to_keep_the_user_agent():
    class Browser:
        version = "140.0"

    class Context:
        browser = Browser()

    cap = Capturer(Context(), None, max_age=timedelta(days=7), max_size=1000,
                   keep_user_agent=False)
    assert cap.keep_user_agent is False and cap.browser_version == "140.0"
    assert Capturer(object(), None, max_age=timedelta(days=7),
                    max_size=1000).browser_version == ""


CALL_LOG = ("APIRequestContext.fetch: read ECONNRESET\nCall log:\n  - > GET " + DOC +
            "\n  - user-agent: Bot/1 (me@example.org)\n  - cookie: cf_clearance=secret")


def test_a_failed_document_request_keeps_only_the_first_line_of_the_error():
    rec = recorder()
    rec.handle(FakeRoute(error=RuntimeError(CALL_LOG)), FakeRequest(DOC, main=True))
    assert rec.outcome == "error"
    assert rec.error == "APIRequestContext.fetch: read ECONNRESET"


def test_an_unexpected_failure_keeps_only_the_first_line_of_the_error():
    rec = recorder()
    route = FakeRoute(FakeResponse(200, {}, HTML))
    route.fulfill = lambda **kwargs: (_ for _ in ()).throw(RuntimeError(CALL_LOG))
    rec.handle(route, FakeRequest(DOC, main=True))
    assert rec.outcome == "error" and "\n" not in rec.error and "cookie" not in rec.error
