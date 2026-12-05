"""A file too large to pass through route.fulfill reaches the browser anyway.

A 95 MB body handed to route.fulfill closed the page about 40 seconds later (a
94 MB GIF on unsloth.ai did, and its server sends no Content-Length). Such a
file is now stored and shown, both when the page is captured and when it is
printed; a file over the size limit is left out without closing the browser.
"""
import http.server
import struct
import threading
from pathlib import Path

import pymupdf
import pytest

from sitepdf.archive import RecordedFile, open_archive
from sitepdf.capture import capture_session
from sitepdf.profiles import GENERIC
from sitepdf.replay import replay_worker

pytestmark = pytest.mark.integration

# the script adds a link once the picture has loaded, so the visit's links tell
# whether the browser was able to show it
PAGE = b"""<html><head><title>Guide</title></head><body><main><h1>Guide</h1>
<img id="big" src="/big.bmp">
<script>
  const img = document.getElementById("big");
  img.onload = () => document.querySelector("main").insertAdjacentHTML(
    "beforeend", '<a href="/docs/shown-' + img.naturalWidth + '">shown</a>');
</script></main></body></html>"""


def bitmap(megabytes: int) -> bytes:
    """A real, plain white BMP picture of about this size."""
    width = 4000
    height = megabytes * 1024 * 1024 // (width * 3)
    pixels = width * height * 3
    return (b"BM" + struct.pack("<IHHI", 54 + pixels, 0, 0, 54)
            + struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, pixels, 2835, 2835, 0, 0)
            + b"\xff" * pixels)


@pytest.fixture(scope="module")
def big() -> bytes:
    return bitmap(95)


@pytest.fixture
def server(big):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            if self.path == "/big.bmp":
                # no Content-Length: the body ends when the connection closes
                self.send_header("Content-Type", "image/bmp")
                self.end_headers()
                try:
                    self.wfile.write(big)
                except OSError:
                    pass
                return
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def visit_twice(tmp_path: Path, server: str, max_size_mb: float):
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=max_size_mb) as cap:
        result = cap.visit(f"{server}/docs/a", None, profile=GENERIC)
        again = cap.visit(f"{server}/docs/b", None, profile=GENERIC)
    [picture] = [f for f in result.files if f.url.endswith("/big.bmp")]
    return result, again, picture


def test_a_large_file_within_the_limit_is_shown_and_recorded(tmp_path: Path, server, big,
                                                            capsys):
    result, again, picture = visit_twice(tmp_path, server, max_size_mb=200)
    assert result.outcome == "loaded" and again.outcome == "loaded"
    assert picture.body == big and not picture.skipped
    assert f"{server}/docs/shown-4000" in result.links
    assert "starting a new one" not in capsys.readouterr().out


def test_a_file_over_the_limit_is_left_out_and_the_browser_stays_open(tmp_path: Path, server,
                                                                     capsys):
    result, again, picture = visit_twice(tmp_path, server, max_size_mb=20)
    assert result.outcome == "loaded" and again.outcome == "loaded"
    assert picture.skipped and picture.body is None and picture.status == 200
    assert "starting a new one" not in capsys.readouterr().out


def test_a_large_stored_file_is_printed(tmp_path: Path, big):
    path = tmp_path / "s.sqlite"
    with open_archive(path) as archive:
        run = archive.start_run("sync")
        page = archive.ensure_page("https://e.com/docs/a")
        archive.save_capture(
            page.id, run, html=PAGE, content_hash="a", final_url="https://e.com/docs/a",
            title="Guide",
            files=[RecordedFile("https://e.com/big.bmp", 200,
                                {"content-type": "image/bmp"}, big)])
        version = archive.newest_version(page.id)
    out = tmp_path / "a.pdf"
    with replay_worker(path, zoom=1.0, margin="0", hide_css="", consent="off") as render:
        misses = render(version, out)
    assert misses == []
    with pymupdf.open(str(out)) as doc:
        assert "Guide" in doc[0].get_text()
        assert "shown" in "".join(p.get_text() for p in doc)
        assert any(p.get_images() for p in doc)
