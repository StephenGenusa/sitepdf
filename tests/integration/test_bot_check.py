"""A site behind a script bot check is captured after one warm-up visit passes the check."""
import http.server
import threading
from pathlib import Path

import pytest

from sitepdf.archive import open_archive
from sitepdf.capture import capture_session
from sitepdf.profiles import GENERIC

pytestmark = pytest.mark.integration

CHALLENGE = b"""<html><head><title>Client Challenge</title></head><body>
<p>Checking your browser</p>
<script>setTimeout(() => { document.cookie = "passed=1; path=/"; location.reload(); }, 300);</script>
</body></html>"""
REAL = b"""<html><head><title>Real page</title></head><body><h1>Real page</h1></body></html>"""


@pytest.fixture
def server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = REAL if "passed=1" in (self.headers.get("Cookie") or "") else CHALLENGE
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/docs/a"
    httpd.shutdown()
    httpd.server_close()


def test_warm_up_lets_the_capture_see_the_real_page(tmp_path: Path, server):
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=20) as cap:
        cap.warm_up(server)
        result = cap.visit(server, None, profile=GENERIC)
    assert result.outcome == "loaded"
    assert b"Real page" in result.server_html


def test_warm_up_on_an_ordinary_page_is_harmless(tmp_path: Path, server):
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=20) as cap:
        cap.warm_up(server)
        cap.warm_up(server)  # the cookie is already set; the real page loads at once
