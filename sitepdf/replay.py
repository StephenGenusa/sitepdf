"""Print archived pages with every request answered from the archive."""
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qsl, urldefrag, urlsplit

import pymupdf

from sitepdf.archive import Archive, AssetVersionRow, VersionRow, open_reader
from sitepdf.browser import SCROLL_JS, wait_for_quiet
from sitepdf.consent import dismiss_consent
from sitepdf.images import MAX_WIDTH, shrink_images
from sitepdf.largefiles import PERMISSION, LargeFiles, answer
from sitepdf.urls import try_normalize
from sitepdf.layout import stack_tall_columns


def pdf_pages(path) -> int:
    with pymupdf.open(str(path)) as doc:
        return doc.page_count


# query keys that only mark a version of the same file, e.g. style.css?v=2
VERSION_KEYS = frozenset({"v", "ver", "version", "t", "ts", "_", "cb", "rev", "hash"})


def same_file(a: str, b: str) -> bool:
    """Whether two URLs name the same file, ignoring version-only query keys.

    Any other query key names the file itself, e.g. load.php?modules=startup
    and load.php?modules=jquery are different scripts.
    """
    pa, pb = urlsplit(a), urlsplit(b)
    if pa._replace(query="", fragment="") != pb._replace(query="", fragment=""):
        return False

    def named(query: str) -> list[tuple[str, str]]:
        return sorted((k, v) for k, v in parse_qsl(query, keep_blank_values=True)
                      if k not in VERSION_KEYS)
    return named(pa.query) == named(pb.query)


def match_file(archive: Archive, version: VersionRow,
               files: dict[str, AssetVersionRow], url: str, *,
               nearest: bool = False) -> AssetVersionRow | None:
    """nearest is for imported archives, which do not record which file a page used."""
    if url in files:
        return files[url]
    for request_url, row in files.items():
        if same_file(request_url, url):
            return row
    if nearest:
        return archive.asset_version_nearest(url, version.captured_at)
    return archive.asset_version_before(url, version.captured_at)


# A page may load again from its own address, e.g. GitBook reloads after a
# cookie choice. More loads than this is a page that keeps reloading.
MAX_DOCUMENT_LOADS = 3


class ReplayHandler:
    def __init__(self, archive: Archive, version: VersionRow, is_main_document,
                 large: LargeFiles | None = None, nearest: bool = False):
        self.archive = archive
        self.nearest = nearest
        self.version = version
        self.is_main_document = is_main_document
        self.large = large  # hands files too big for route.fulfill to the browser
        self.html = archive.get_blob(version.html_sha256)
        self.files = archive.version_assets(version.id)
        self.document_url: str | None = None  # the address the page first loaded from
        self.documents_served = 0
        self.misses: list[str] = []

    def _page_at(self, url: str) -> VersionRow | None:
        """Another page of an imported archive, asked for as a file (a frame, a fetch).

        An import stores each HTML response of the site as a page, so it is
        not among the files; the version nearest this page in time answers.
        """
        key = try_normalize(urldefrag(url).url)
        page = self.archive.get_page(key) if key else None
        if page is None:
            return None
        return self.archive.version_nearest(page.id, self.version.captured_at)

    def handle(self, route, request) -> None:
        try:
            if self.large is not None and self.large.is_ours(request.url):
                route.continue_()  # the browser following our redirect for a large file
                return
            if self.is_main_document(request):
                address = urldefrag(request.url).url
                if self.documents_served and (address != self.document_url
                                              or self.documents_served >= MAX_DOCUMENT_LOADS):
                    route.abort()  # going to another page, or reloading without end
                    return
                self.document_url = address
                self.documents_served += 1
                route.fulfill(status=200,
                              headers={"content-type": self.version.content_type
                                       or "text/html; charset=utf-8"},
                              body=self.html)
                return
            row = match_file(self.archive, self.version, self.files, request.url,
                             nearest=self.nearest)
            if (row is None or row.sha256 is None) and self.nearest:
                embedded = self._page_at(request.url)
                if embedded is not None:
                    route.fulfill(status=200,
                                  headers={"content-type": embedded.content_type
                                           or "text/html; charset=utf-8"},
                                  body=self.archive.get_blob(embedded.html_sha256))
                    return
            if row is None or row.sha256 is None:
                self.misses.append(request.url)
                route.fulfill(status=404, body=b"")
                return
            headers = row.headers
            if getattr(request, "resource_type", "") == "image":
                # let the page read the picture, so a wide one can be redrawn smaller
                headers = {k: v for k, v in headers.items()
                           if k.lower() != "access-control-allow-origin"}
                headers["access-control-allow-origin"] = "*"
            answer(route, self.large, status=row.status_code, headers=headers,
                   body=self.archive.get_blob(row.sha256))
        except Exception:
            # never leave the route unresolved; answer as a miss instead
            self.misses.append(request.url)
            try:
                route.fulfill(status=404, body=b"")
            except Exception:
                try:
                    route.abort()
                except Exception:
                    pass


@contextmanager
def replay_renderer(archive: Archive, *, zoom: float, margin: str, hide_css: str,
                    consent: str = "reject", content_selector: str = "",
                    max_image_width: int = MAX_WIDTH,
                    idle_ms: int = 3000, settle_ms: int = 300):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        # DNS backstop: any request that slips past routing cannot resolve a host
        # (127.0.0.1 is left reachable for LargeFiles)
        browser = p.chromium.launch(
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        large = LargeFiles()
        site = archive.get_site()
        # an imported archive has no record of which files a page used
        nearest = site is not None and site.origin == "import"

        def render(version: VersionRow, out_path) -> list[str]:
            context = browser.new_context(service_workers="block", color_scheme="light")
            context.grant_permissions([PERMISSION])  # for LargeFiles
            page = context.new_page()
            handler = ReplayHandler(
                archive, version,
                lambda r: r.is_navigation_request() and r.frame == page.main_frame,
                large=large, nearest=nearest)
            loads = []  # one entry each time the page finishes loading
            page.on("load", lambda _: loads.append(1))

            def prepare() -> None:
                wait_for_quiet(page, idle_ms)
                page.evaluate(SCROLL_JS)
                page.wait_for_timeout(settle_ms)
            context.route(re.compile(".*"), handler.handle)
            # printing has no server to talk to. A routed WebSocket that is never
            # connected to its server stays inside the browser, so doing nothing
            # keeps it offline. Calling ws.close() here hangs: the handler runs on
            # Playwright's own event loop, and the call waits for that same loop.
            context.route_web_socket(re.compile(".*"), lambda ws: None)
            try:
                page.goto(version.final_url, wait_until="load", timeout=60_000)
                prepare()
                dismiss_consent(page, mode=consent)
                if handler.documents_served > 1:
                    # pressing the notice's button reloaded the page; printing now
                    # would print an empty page. Wait for each reload to finish,
                    # then only hide a notice that is back, since pressing its
                    # button would reload again.
                    deadline = time.monotonic() + 60
                    while len(loads) < handler.documents_served and time.monotonic() < deadline:
                        page.wait_for_timeout(100)
                    prepare()
                    if consent != "off":
                        dismiss_consent(page, mode="hide")
                if hide_css:
                    page.add_style_tag(content=hide_css)
                shrink_images(page, max_image_width)
                options = dict(scale=zoom, print_background=True,
                               margin={"top": margin, "right": margin,
                                       "bottom": margin, "left": margin})
                page.pdf(path=str(out_path), **options)
                if content_selector and stack_tall_columns(
                        page, content_selector, margin=margin, zoom=zoom):
                    # how Chromium lays a page out for paper cannot be measured
                    # on screen, so print it stacked too and keep the shorter
                    out = Path(out_path)
                    stacked = out.with_name(out.stem + ".stacked.pdf")
                    try:
                        page.pdf(path=str(stacked), **options)
                        if pdf_pages(stacked) < pdf_pages(out):
                            os.replace(stacked, out)
                    finally:
                        stacked.unlink(missing_ok=True)
            finally:
                context.unroute_all(behavior="ignoreErrors")
                context.close()
                large.clear()
            return handler.misses

        try:
            yield render
        finally:
            browser.close()
            large.close()


@contextmanager
def replay_worker(path, *, zoom: float, margin: str, hide_css: str,
                  consent: str = "reject", content_selector: str = "",
                  max_image_width: int = MAX_WIDTH):
    """One printing thread's renderer, with its own archive connection and browser.

    Enter it on the thread that will use it: neither a sqlite3 connection nor
    the sync Playwright API may move between threads.
    """
    with open_reader(path) as reader, replay_renderer(
            reader, zoom=zoom, margin=margin, hide_css=hide_css,
            consent=consent, content_selector=content_selector,
            max_image_width=max_image_width) as render:
        yield render
