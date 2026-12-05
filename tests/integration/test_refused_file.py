"""A file the server refuses with "429 Too Many Requests" is asked for again.

Wikipedia's image server refused 4 pictures of one article. The refusals were
stored as if they were the pictures, counted as downloaded, and reused from the
archive when the page was reloaded, so the printed page showed empty frames.

A real Chromium loads the page from a real local web server that refuses the
picture a set number of times.
"""
import base64
import http.server
import threading
import time
from pathlib import Path

import pytest

from sitepdf.archive import open_archive
from sitepdf.capture import capture_session
from sitepdf.profiles import GENERIC
from sitepdf.sync import SyncStats, save_loaded

pytestmark = pytest.mark.integration

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")

# the script adds a link once the picture has loaded, so the visit's links tell
# whether the browser was able to show it
PAGE = b"""<html><head><title>Guide</title></head><body><main><h1>Guide</h1>
<img id="pic" src="/pic.png">
<script>
  const img = document.getElementById("pic");
  img.onload = () => document.querySelector("main").insertAdjacentHTML(
    "beforeend", '<a href="/docs/shown">shown</a>');
</script></main></body></html>"""


@pytest.fixture
def server():
    state = {"refuse": 0, "asked": 0, "seen": set()}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/pic.png":
                state["asked"] += 1
                if state["asked"] <= state["refuse"]:
                    body = b"Too many requests"
                    self.send_response(429)
                    self.send_header("Retry-After", state.get("retry_after", "1"))
                    self.send_header("Content-Type", "text/html")
                else:
                    time.sleep(state.get("slow", 0))  # a slow answer after the refusals
                    body = PNG
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
            elif self.path.startswith("/many/") and self.path not in state["seen"]:
                state["seen"].add(self.path)  # each of these is refused once
                body = b"Too many requests"
                self.send_response(429)
                self.send_header("Retry-After", "4")
                self.send_header("Content-Type", "text/html")
            else:
                body = PNG if self.path.endswith(".png") else state.get("page", PAGE)
                self.send_response(200)
                self.send_header("Content-Type", "image/png" if body is PNG else "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", state
    httpd.shutdown()
    httpd.server_close()


def test_a_picture_refused_once_is_fetched_again_and_shown(tmp_path: Path, server):
    base, state = server
    state["refuse"] = 1
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=10) as cap:
        result = cap.visit(f"{base}/docs/a", None, profile=GENERIC)
    [picture] = [f for f in result.files if f.url.endswith("/pic.png")]
    assert state["asked"] == 2
    assert (picture.status, picture.body) == (200, PNG)
    assert f"{base}/docs/shown" in result.links


def test_a_picture_always_refused_is_a_failed_file_and_is_fetched_on_the_next_visit(
        tmp_path: Path, server):
    base, state = server
    state["refuse"] = 4  # as many times as one visit asks
    url = f"{base}/docs/a"
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=10) as cap:
        first = cap.visit(url, None, profile=GENERIC)
        stats = SyncStats()
        save_loaded(archive, archive.start_run("sync"), url, first, stats)
        again = cap.visit(url, None, profile=GENERIC, full=True)
    [refused] = [f for f in first.files if f.url.endswith("/pic.png")]
    assert (refused.status, refused.body) == (0, None)
    assert stats.files_failed == 1
    # the refusal was not stored as the picture, so the next visit asks again
    [picture] = [f for f in again.files if f.url.endswith("/pic.png")]
    assert (picture.status, picture.body) == (200, PNG)
    assert picture.reused_version_id is None
    assert f"{base}/docs/shown" in again.links


LAZY_PAGE = (b"<html><head><title>Guide</title></head><body><main><h1>Guide</h1>"
             + b"<p>text</p>" * 400
             + b'<img loading="lazy" width="10" height="10" src="/pic.png">'
             + b'<img loading="lazy" width="10" height="10" src="/other.png">'
             + b"</main></body></html>")


def test_a_refused_picture_that_loads_late_is_waited_for(tmp_path: Path, server):
    """The waits for a refused file must not let the visit end without it.

    Pictures low on a long page are only asked for once the page is scrolled,
    which is near the end of the visit.
    """
    base, state = server
    # three waits of 12 s are longer than the 30 s the scroll step gives pictures
    state["refuse"], state["retry_after"] = 3, "12"
    state["page"] = LAZY_PAGE
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=10) as cap:
        result = cap.visit(f"{base}/docs/a", None, profile=GENERIC)
    got = {f.url.rsplit("/", 1)[-1]: (f.status, f.body) for f in result.files
           if f.url.endswith(".png")}
    assert got == {"pic.png": (200, PNG), "other.png": (200, PNG)}


MANY = 12
MANY_PAGE = (b"<html><head><title>Guide</title></head><body><main><h1>Guide</h1>"
             + b"".join(b'<img width="10" height="10" src="/many/%d.png">' % i
                        for i in range(MANY))
             + b"</main></body></html>")


def test_pictures_refused_together_share_one_wait(tmp_path: Path, server):
    """A page with 27 refused pictures waited 11 s for each in turn, went past
    the 5 minute limit for one page, and ended the whole sync.

    Each of the 12 pictures is refused once and names a wait of 4 s. One after
    another that is 48 s of waiting; shared, it is a few seconds.
    """
    base, state = server
    state["page"] = MANY_PAGE
    with open_archive(tmp_path / "s.sqlite") as archive,             capture_session(archive, max_age_days=7, max_size_mb=10) as cap:
        opened = time.monotonic()
        result = cap.visit(f"{base}/docs/a", None, profile=GENERIC)
        took = time.monotonic() - opened
    pictures = [f for f in result.files if "/many/" in f.url]
    assert [(f.status, f.body) for f in pictures] == [(200, PNG)] * MANY
    assert took < 30, f"the visit took {took:.0f} s"
