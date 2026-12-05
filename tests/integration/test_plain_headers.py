"""--plain-headers: the browser does not name itself headless to the site.

By default Chromium sends "HeadlessChrome" in its User-Agent and sec-ch-ua
headers, and Wikipedia answers 429 "we suspect this request is automated".
"""
import http.server
import threading
from pathlib import Path

import pytest

from sitepdf.archive import open_archive
from sitepdf.capture import capture_session
from sitepdf.listmaker import fetch_pages
from sitepdf.profiles import GENERIC

pytestmark = pytest.mark.integration

PAGE = b"<html><head><title>Guide</title></head><body><h1>Guide</h1></body></html>"


@pytest.fixture
def server():
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(dict(self.headers.items()))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/docs/a", seen
    httpd.shutdown()
    httpd.server_close()


def says_headless(headers: dict) -> bool:
    sent = {k.lower(): v for k, v in headers.items()}
    return "Headless" in sent["user-agent"] + sent.get("sec-ch-ua", "")


@pytest.mark.parametrize("plain, headless", [(False, True), (True, False)])
def test_a_capture_says_headless_unless_plain_headers_are_asked_for(tmp_path: Path, server, plain, headless):
    url, seen = server
    with open_archive(tmp_path / "s.sqlite") as archive, \
            capture_session(archive, max_age_days=7, max_size_mb=20,
                            plain_headers=plain) as cap:
        assert cap.visit(url, None, profile=GENERIC).outcome == "loaded"
    assert says_headless(seen[0]) is headless


def test_make_list_sends_plain_headers_too(server):
    url, seen = server
    [(_, _, html)] = list(fetch_pages([url], plain_headers=True))
    assert "Guide" in html and not says_headless(seen[0])
