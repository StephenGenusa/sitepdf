"""One browser visit per page: a conditional page request, then a recorded load."""
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from sitepdf.archive import PageRow, RecordedFile
from sitepdf.browser import SCROLL_JS, open_browser, settle, wait_for_quiet
from sitepdf.changes import content_hash, replay_headers, should_reuse
from sitepdf.headers import request_pairs, response_pairs
from sitepdf.largefiles import PERMISSION, LargeFiles, answer
from sitepdf.discover import canonical_link, extract_links
from sitepdf.profiles.base import Profile
from sitepdf.progress import say
from sitepdf.titles import page_title
from sitepdf.urls import bare_host, try_normalize


@dataclass
class DocumentResponse:
    url: str  # the URL that was requested
    status: int
    headers: dict
    body: bytes
    raw_headers: list = field(default_factory=list)      # as sent, without cookies
    request_headers: list = field(default_factory=list)  # without credentials


class PageRecorder:
    """Answers every request of one visit.

    The first main-document request is sent by the tool itself with the stored
    etag and last-modified values. A 304, or HTML whose main content matches the
    stored check hash, ends the visit before any other file is requested.
    Otherwise the page loads, and each file is served from the archive when it
    can be reused, or fetched once and recorded.
    """

    def __init__(self, *, is_main_document, stored: PageRow | None,
                 selector: str | None, full: bool, lookup, read_blob,
                 now: datetime, max_age: timedelta, max_size: int,
                 large: LargeFiles | None = None, pause=time.sleep,
                 clock=time.monotonic, keep_user_agent: bool = True):
        # False when the user gave their own User-Agent: it is not stored
        self.keep_user_agent = keep_user_agent
        self.pause = pause  # waits before asking again for a refused file
        self.retrying = 0   # files being asked for again right now
        self.clock = clock
        self.refused_until: dict[str, float] = {}  # host -> when to ask it again
        self.waited = 0.0   # seconds this visit has waited for refused files
        self.is_main_document = is_main_document
        self.stored = stored
        self.selector = selector  # None: never take the unchanged shortcut
        self.full = full          # True: no conditional headers, no shortcut
        self.lookup = lookup
        self.read_blob = read_blob
        self.now = now
        self.max_age = max_age
        self.max_size = max_size
        self.large = large  # hands files too big for route.fulfill to the browser
        self.outcome: str | None = None
        self.document: DocumentResponse | None = None
        self.redirect_to: str | None = None
        self.redirect_status: int | None = None   # of a 3xx answer to the document
        self.redirect_headers: list | None = None
        self.navigated_to: str | None = None  # where a script sent the loaded page
        self.check_hash: str | None = None
        self.error = ""
        self.retry_after: float | None = None  # seconds a 429 or 503 asked us to wait
        self.files: list[RecordedFile] = []

    def handle(self, route, request) -> None:
        # Playwright never resolves a route that raises, so every failure must
        # end in an abort or a fulfill. Anything unexpected is caught here.
        if self.large is not None and self.large.is_ours(request.url):
            # the browser following our own redirect for a large file
            try:
                route.continue_()
            except Exception:
                _abort(route)
            return
        if self.is_main_document(request):
            if self.outcome is None:
                try:
                    self._document(route, request)
                except Exception as exc:
                    self.outcome, self.error = "error", first_line(exc)
                    _abort(route)
            else:
                # never let the page navigate away mid-visit; a loaded page that
                # tries is a script redirect, e.g. a Quarto alias page
                if (self.outcome == "loaded" and self.navigated_to is None
                        and not self._same_page(request.url)):
                    self.navigated_to = request.url
                _abort(route)
            return
        if self.outcome != "loaded":
            _abort(route)
            return
        if (getattr(request, "method", "GET") != "GET"
                or getattr(request, "resource_type", "other") == "ping"):
            # only GET files are recorded or replayed; capture is online, so the
            # rest (form posts, API calls, beacons) go to the network unrecorded
            try:
                route.continue_()
            except Exception:
                _abort(route)
            return
        try:
            self._file(route, request)
        except Exception:
            self.files.append(RecordedFile(request.url, 0, {}, None))
            _abort(route)

    def _same_page(self, url: str) -> bool:
        """Whether url is the loaded document again, e.g. a reload or a #section."""
        key = try_normalize(url)
        return key is not None and key == try_normalize(self.document.url)

    def _request_headers(self, request) -> dict:
        headers = dict(request.headers)
        if not self.full and self.stored is not None:
            if self.stored.etag:
                headers["if-none-match"] = self.stored.etag
            if self.stored.last_modified:
                headers["if-modified-since"] = self.stored.last_modified
        return headers

    def _document(self, route, request) -> None:
        sent = self._request_headers(request)
        try:
            resp = route.fetch(headers=sent, max_redirects=0)
        except Exception as exc:
            self.outcome, self.error = "error", first_line(exc)
            route.abort()
            return
        status = resp.status
        if status == 304:
            self.outcome = "unchanged"
            route.abort()
            return
        if 300 <= status < 400 and resp.headers.get("location"):
            self.outcome = "redirect"
            self.redirect_to = urljoin(request.url, resp.headers["location"])
            self.redirect_status = status
            self.redirect_headers = response_pairs(resp)
            route.abort()
            return
        if status in (404, 410):
            self.outcome = "gone"
            route.abort()
            return
        if status in (429, 503):
            self.retry_after = parse_retry_after(resp.headers.get("retry-after"), self.now)
        if status != 200:
            self.outcome, self.error = "error", f"HTTP {status}"
            route.abort()
            return
        body = resp.body()
        self.document = DocumentResponse(
            request.url, status, dict(resp.headers), body,
            raw_headers=response_pairs(resp),
            request_headers=request_pairs(sent, keep_user_agent=self.keep_user_agent))
        if self.selector is not None:
            text = body.decode("utf-8", "replace")
            # same fallback as Capturer.visit, so a stored body hash can match
            self.check_hash = (content_hash(text, self.selector)
                               or content_hash(text, "body"))
            if (not self.full and self.stored is not None
                    and self.check_hash is not None
                    and self.check_hash == self.stored.check_hash):
                self.outcome = "unchanged"
                route.abort()
                return
        self.outcome = "loaded"
        route.fulfill(status=status, headers=replay_headers(resp.headers), body=body)

    def _fetch_file(self, route, headers: dict, url: str = ""):
        """The file's response, asked for again after a wait while the server refuses."""
        retrying = False
        host = urlsplit(url).netloc
        try:
            for attempt in range(len(FILE_WAITS) + 1):
                try:
                    resp = route.fetch(headers=headers)
                except Exception:
                    return None
                if not _refused(resp):
                    return resp
                # Files are refused in batches, and the waits run one after
                # another. The wait is counted from the refusal, before anything
                # else can run, so one wait serves every file of the batch.
                refused_at = self.clock()
                asked = parse_retry_after(resp.headers.get("retry-after"), self.now)
                wait = min(FILE_WAIT_LIMIT,
                           max(FILE_WAITS[min(attempt, len(FILE_WAITS) - 1)], asked or 0.0))
                self.refused_until[host] = max(self.refused_until.get(host, 0.0),
                                               refused_at + wait)
                resp.dispose()
                if attempt == len(FILE_WAITS):
                    return None
                if not retrying:
                    retrying = True
                    self.retrying += 1  # Capturer.visit waits for this file
                remaining = self.refused_until[host] - self.clock()
                if remaining > 0:
                    if self.waited + remaining > FILE_WAIT_BUDGET:
                        return None  # this visit has waited long enough
                    self.waited += remaining
                    self.pause(remaining)
            return None
        finally:
            if retrying:
                self.retrying -= 1

    def _file(self, route, request) -> None:
        url = request.url
        newest = self.lookup(url)
        if should_reuse(url, newest, self.now, self.max_age):
            answer(route, self.large, status=newest.status_code, headers=newest.headers,
                   body=self.read_blob(newest.sha256))
            self.files.append(RecordedFile(url, newest.status_code, newest.headers,
                                           None, reused_version_id=newest.id))
            return
        # Drop Range so media is stored as a full 200, not a partial 206, and the
        # conditional headers the browser adds when revalidating its own cache, so
        # the server never answers 304 with an empty body that we would store.
        skip = {"range", "if-none-match", "if-modified-since", "if-match",
                "if-unmodified-since", "if-range"}
        headers_in = {k: v for k, v in request.headers.items() if k.lower() not in skip}
        resp = self._fetch_file(route, headers_in, url)
        if resp is None:
            # the request failed, or the server still refuses. A refusal is not
            # the file: storing it would print an empty frame and be reused later.
            self.files.append(RecordedFile(url, 0, {}, None))
            _abort(route)
            return
        if 300 <= resp.status < 400:
            # never store a redirect or a 304 as a file version
            self.files.append(RecordedFile(url, 0, {}, None))
            _abort(route)
            return
        headers = replay_headers(resp.headers)
        kept = dict(raw_headers=response_pairs(resp),
                    request_headers=request_pairs(
                        headers_in, keep_user_agent=self.keep_user_agent))
        declared = resp.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > self.max_size:
            # reading a body this large and passing it back to the browser can
            # kill Playwright's driver (a 186 MB GIF did). The file is not stored,
            # so a printed page could not show it either.
            resp.dispose()
            self.files.append(RecordedFile(url, resp.status, headers, None,
                                           skipped=True, **kept))
            _abort(route)
            return
        body = resp.body()
        if len(body) > self.max_size:
            # the server declared no size, so the body had to be read to find
            # out. It is over the limit and will not be stored, so a printed
            # page could not show it; do not hand it to the browser either.
            self.files.append(RecordedFile(url, resp.status, headers, None,
                                           skipped=True, **kept))
            _abort(route)
            return
        answer(route, self.large, status=resp.status, headers=headers, body=body)
        self.files.append(RecordedFile(url, resp.status, headers, body, **kept))


# How long a visit waits for files that are being asked for again, in seconds
RETRY_BUDGET = 180.0

# Seconds to wait before asking again for a file the server refused; a longer
# Retry-After is honoured up to FILE_WAIT_LIMIT. The wait holds up the whole
# visit, which is the point: the server said it is being asked too fast.
FILE_WAITS = (2.0, 5.0, 10.0)
FILE_WAIT_LIMIT = 30.0
# All the waits of one visit together. A visit that went past the watchdog's
# limit ended the whole sync; files still refused after this are failed files.
FILE_WAIT_BUDGET = 120.0


def first_line(exc: Exception) -> str:
    """The error without Playwright's call log, which lists every request header.

    The log holds the cookies and User-Agent that were sent, and the error is
    stored with the page.
    """
    return (str(exc).splitlines() or [type(exc).__name__])[0]


def _refused(resp) -> bool:
    """Too Many Requests, or a 503 that names a wait: try again later, do not store."""
    return resp.status == 429 or (resp.status == 503
                                  and bool(resp.headers.get("retry-after")))


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds to wait from a Retry-After header: a number, or a date (0 if past)."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - now).total_seconds())


def _abort(route) -> None:
    try:
        route.abort()
    except Exception:
        pass  # the route may already be settled; nothing else to do


@dataclass
class VisitResult:
    outcome: str        # unchanged | loaded | gone | redirect | error
    requested_url: str
    status: int = 0
    redirect_to: str | None = None
    error: str = ""
    server_html: bytes | None = None
    etag: str | None = None
    content_type: str | None = None
    last_modified: str | None = None
    check_hash: str | None = None
    final_url: str | None = None    # raw URL the page loaded at
    content_hash: str | None = None
    title: str | None = None
    links: list[str] = field(default_factory=list)
    canonical: str | None = None   # the page's <link rel="canonical">
    sidebar_html: str | None = None
    files: list[RecordedFile] = field(default_factory=list)
    profile: Profile | None = None
    retry_after: float | None = None  # seconds a 429 or 503 asked us to wait
    headers: list | None = None          # the document's, as sent, without cookies
    request_headers: list | None = None  # the document request's, without credentials
    redirect_status: int | None = None   # the 3xx status of an HTTP redirect
    redirect_headers: list | None = None
    redirect_kind: str = "http"          # http | script | canonical


BROWSER_ERROR_PAGE = "the browser showed its error page"


def looks_like_bot_check(result: VisitResult) -> bool:
    """A loaded page with no links to its own site and little text, e.g. a bot check.

    Such a page sets a cookie from script and reloads; Capturer.warm_up lets
    it finish. A real start page links to other pages on its site.
    """
    reloaded = result.outcome == "error" and result.error == BROWSER_ERROR_PAGE
    if not (result.outcome == "loaded" or reloaded) or not result.server_html:
        return False
    html = result.server_html.decode("utf-8", "replace")
    host = bare_host(urlsplit(result.requested_url).netloc)
    links = [u for u in extract_links(html, result.requested_url)
             if bare_host(urlsplit(u).netloc) == host]
    text = BeautifulSoup(html, "lxml").get_text(" ", strip=True)
    return not links and len(text) < 1000


class Capturer:
    def __init__(self, context, archive, *, max_age: timedelta, max_size: int,
                 idle_ms: int = 10_000, settle_ms: int = 500, reopen=None,
                 large: LargeFiles | None = None, keep_user_agent: bool = True):
        """reopen() starts a new browser and returns its context, for when this one closes.

        keep_user_agent is False when the user gave their own User-Agent,
        which is then left out of the request headers that are stored.
        """
        self.keep_user_agent = keep_user_agent
        self.context = context
        self.reopen = reopen
        self.large = large
        self.warmed: list[str] = []  # pages warm_up loaded, to load again in a new browser
        self.archive = archive
        self.max_age = max_age
        self.max_size = max_size
        self.idle_ms = idle_ms
        self.settle_ms = settle_ms

    @property
    def browser_version(self) -> str:
        """The browser's version, e.g. 140.0.7339.16, or "" when it cannot say."""
        return getattr(getattr(self.context, "browser", None), "version", "") or ""

    def warm_up(self, url: str, limit_ms: int = 15_000) -> None:
        """Load url once in an ordinary tab, so a script bot check can pass.

        Some sites first answer with a check page whose script sets a cookie
        and reloads. visit() blocks that reload to record exactly one document,
        so the check would never finish and the check page would be stored.
        The cookie set here stays in the context for every later visit. Waits
        until the address and title stop changing, at most limit_ms.
        """
        if url not in self.warmed:
            self.warmed.append(url)
        self._warm(self._new_page(), url, limit_ms)

    def _warm(self, page, url: str, limit_ms: int = 15_000) -> None:
        try:
            settle(page, url, limit_ms)
        except Exception as exc:
            say(f"  warning: warm-up visit to {url} failed "
                f"({(str(exc).splitlines() or [type(exc).__name__])[0]}); continuing")
        finally:
            page.close()

    def _new_page(self):
        """A new tab; when the browser has closed, e.g. it crashed, in a new browser.

        Without this every later visit of the run fails. The new browser has
        no cookies, so the warm-up pages are loaded again first.
        """
        from playwright.sync_api import Error as PlaywrightError
        try:
            return self.context.new_page()
        except PlaywrightError as exc:
            if self.reopen is None:
                raise
            say(f"  the browser closed ({(str(exc).splitlines() or [type(exc).__name__])[0]}); "
                "starting a new one")
            self.context = self.reopen()
            for url in self.warmed:
                self._warm(self.context.new_page(), url)
            return self.context.new_page()

    def visit(self, url: str, stored: PageRow | None, *, profile: Profile | None = None,
              choose_profile=None, full: bool = False,
              read_sidebar: bool = False) -> VisitResult:
        """Visit one page. Pass profile, or choose_profile(server_html) -> Profile."""
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        page = self._new_page()
        selector = (profile.content_selector
                    if profile is not None and profile.static_content else None)
        rec = PageRecorder(
            is_main_document=lambda r: (r.is_navigation_request()
                                        and r.frame == page.main_frame),
            stored=stored, selector=selector, full=full,
            lookup=self.archive.newest_asset_version, read_blob=self.archive.get_blob,
            now=datetime.now(timezone.utc), max_age=self.max_age,
            max_size=self.max_size, large=self.large,
            keep_user_agent=self.keep_user_agent)
        page.route("**/*", rec.handle)
        try:
            try:
                page.goto(url, wait_until="load", timeout=60_000)
            except PlaywrightTimeout as exc:
                # a slow load after the page and files are in hand is still a load;
                # an error here would retry and download everything again
                if rec.outcome is None:
                    return VisitResult("error", url, error=str(exc).splitlines()[0])
            except PlaywrightError as exc:
                if rec.outcome is None or (rec.outcome == "loaded"
                                           and rec.navigated_to is None):
                    return VisitResult("error", url, error=str(exc).splitlines()[0])
            result = VisitResult(rec.outcome or "error", url,
                                 status=rec.document.status if rec.document else 0,
                                 redirect_to=rec.redirect_to, error=rec.error,
                                 check_hash=rec.check_hash, retry_after=rec.retry_after,
                                 redirect_status=rec.redirect_status,
                                 redirect_headers=rec.redirect_headers)
            if rec.document is not None:
                result.headers = rec.document.raw_headers
                result.request_headers = rec.document.request_headers
                result.server_html = rec.document.body
                result.etag = rec.document.headers.get("etag")
                result.content_type = rec.document.headers.get("content-type")
                result.last_modified = rec.document.headers.get("last-modified")
            if rec.outcome != "loaded":
                return result

            server_text = rec.document.body.decode("utf-8", "replace")
            if profile is None:
                profile = choose_profile(server_text)
            result.profile = profile
            main_sel = profile.content_selector
            html, base = None, rec.document.url
            try:
                wait_for_quiet(page, self.idle_ms)
                if read_sidebar:
                    if profile.expand_js:
                        try:
                            page.evaluate(profile.expand_js)
                            page.wait_for_timeout(500)
                        except Exception as exc:
                            say(f"  warning: could not expand the sidebar ({exc});"
                                  " continuing with the page as loaded")
                    result.sidebar_html = page.content()
                page.evaluate(SCROLL_JS)
                page.wait_for_timeout(self.settle_ms)
                # a refused file is asked for again after a wait; ending the
                # visit meanwhile would leave it out without a word
                deadline = time.monotonic() + RETRY_BUDGET
                while rec.retrying and time.monotonic() < deadline:
                    page.wait_for_timeout(250)
                html = page.content()
                result.final_url = base = page.url
            except Exception as exc:
                # the page and its files are in hand; keep them rather than lose
                # the whole visit (e.g. "the page is navigating")
                result.error = (str(exc).splitlines() or [type(exc).__name__])[0]
                say(f"  warning: {url}: {result.error}; keeping the page as "
                      "the server sent it")
            if rec.navigated_to is not None:
                # the page is only a pointer to another page; follow it like a
                # server redirect instead of storing the stub
                return VisitResult("redirect", url, status=result.status,
                                   redirect_to=rec.navigated_to,
                                   redirect_kind="script")
            if (result.final_url or "").startswith("chrome-error:"):
                # the tab ended on Chrome's own error page; storing it would
                # replace a good version with a page that cannot be printed
                # (a bot check whose reload was blocked ends here too, so keep
                # what the server sent for looks_like_bot_check)
                return VisitResult("error", url, status=result.status,
                                   error=BROWSER_ERROR_PAGE,
                                   server_html=result.server_html)
            source = html if html is not None else server_text
            # a page without the profile's content element is hashed whole, so
            # its changes are still noticed
            result.content_hash = (content_hash(source, main_sel)
                                   or content_hash(source, "body"))
            if result.check_hash is None:
                result.check_hash = (content_hash(server_text, main_sel)
                                     or content_hash(server_text, "body"))
            result.title = page_title(source, main_sel)
            result.links = extract_links(source, base)
            result.canonical = canonical_link(source, base)
            result.files = list(rec.files)
            return result
        finally:
            # handlers still running when the page closes must not log TargetClosedError
            page.unroute_all(behavior="ignoreErrors")
            page.close()
            if self.large is not None:
                self.large.clear()


@contextmanager
def capture_session(archive, *, max_age_days: float, max_size_mb: float,
                    plain_headers: bool = False, user_agent: str = ""):
    """plain_headers: see open_browser. user_agent: sent with every request when given."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browsers = []

        def open_context():
            browser, options = open_browser(p, plain_headers=plain_headers)
            if user_agent:
                options = {**options, "user_agent": user_agent}
            browsers.append(browser)
            context = browser.new_context(service_workers="block", color_scheme="light",
                                          **options)
            context.grant_permissions([PERMISSION])  # for LargeFiles
            return context

        large = LargeFiles()
        try:
            yield Capturer(open_context(), archive, max_age=timedelta(days=max_age_days),
                           max_size=int(max_size_mb * 1024 * 1024), reopen=open_context,
                           large=large, keep_user_agent=not user_agent)
        finally:
            large.close()
            for browser in browsers:
                try:
                    browser.close()
                except Exception:
                    pass  # the one that closed by itself
