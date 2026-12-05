"""A sync goes on after its browser closes: the next visit starts a new browser.

The tests close the real browser from outside to stand in for a crash; the
next call then fails the same way, "Target page, context or browser has been
closed".
"""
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


def serve(respond):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = respond(self)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/docs/a"


@pytest.fixture
def plain_server():
    httpd, url = serve(lambda request: REAL)
    yield url
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def checked_server():
    httpd, url = serve(lambda request: REAL if "passed=1" in (request.headers.get("Cookie") or "")
                       else CHALLENGE)
    yield url
    httpd.shutdown()
    httpd.server_close()


def test_a_visit_after_the_browser_closed_starts_a_new_browser(tmp_path: Path, plain_server,
                                                               capsys):
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=20) as cap:
        assert cap.visit(plain_server, None, profile=GENERIC).outcome == "loaded"
        cap.context.browser.close()
        result = cap.visit(plain_server, None, profile=GENERIC)
        again = cap.visit(plain_server, None, profile=GENERIC)
    assert result.outcome == "loaded" and b"Real page" in result.server_html
    assert again.outcome == "loaded"
    assert capsys.readouterr().out.count("starting a new one") == 1


def test_the_new_browser_passes_the_bot_check_again(tmp_path: Path, checked_server):
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=20) as cap:
        cap.warm_up(checked_server)
        cap.context.browser.close()  # the cookie that passed the check goes with it
        result = cap.visit(checked_server, None, profile=GENERIC)
    assert result.outcome == "loaded"
    assert b"Real page" in result.server_html
