"""--user-agent: the browser names itself to the site as asked.

Wikipedia asks programs for a User-Agent with contact details. On 2026-11-27
it refused 8 of 10 page requests sent with Chromium's own User-Agent and none
of 10 sent with one that gave a contact address.

A real Chromium loads a page and a picture from a real local web server.
"""
import http.server
import threading
from pathlib import Path

import pytest

from sitepdf.archive import open_archive
from sitepdf.capture import capture_session
from sitepdf.profiles import GENERIC

pytestmark = pytest.mark.integration

PAGE = (b"<html><head><title>Guide</title></head><body><h1>Guide</h1>"
        b'<img src="/pic.png"></body></html>')
AGENT = "ExampleBot/1.0 (contact@example.org)"


@pytest.fixture
def server():
    seen = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen[self.path] = {k.lower(): v for k, v in self.headers.items()}
            body = b"" if self.path == "/pic.png" else PAGE
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/docs/a", seen
    httpd.shutdown()
    httpd.server_close()


def test_the_page_and_its_files_are_asked_for_with_the_given_user_agent(tmp_path: Path, server):
    url, seen = server
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=20,
                            user_agent=AGENT) as cap:
        assert cap.visit(url, None, profile=GENERIC).outcome == "loaded"
    assert seen["/docs/a"]["user-agent"] == AGENT
    assert seen["/pic.png"]["user-agent"] == AGENT


def test_without_the_option_the_browser_sends_its_own(tmp_path: Path, server):
    url, seen = server
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=20) as cap:
        assert cap.visit(url, None, profile=GENERIC).outcome == "loaded"
    assert "Chrome" in seen["/docs/a"]["user-agent"]
