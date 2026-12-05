"""A real sync records status, headers and redirects, and never cookies or a custom User-Agent."""
import functools
import http.server
import shutil
import threading
from pathlib import Path

import pytest

from site_pdf import main
from sitepdf.archive import open_archive

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).parent.parent / "fixtures" / "site"
QUIET = ["--delay", "0", "--check-delay", "0", "--jitter", "0"]
CONTACT = "me@example.org"


class Handler(http.server.SimpleHTTPRequestHandler):
    """Sets a cookie on every answer, and redirects /old.html to /a.html."""

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/old.html":
            self.send_response(301)
            self.send_header("Location", "/a.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        super().do_GET()

    def end_headers(self):
        self.send_header("Set-Cookie", "session=secret-token")
        super().end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def site(tmp_path: Path):
    root = tmp_path / "site"
    shutil.copytree(FIXTURE, root)
    index = root / "index.html"
    index.write_text(index.read_text(encoding="utf-8").replace(
        "</nav>", ' <a href="old.html">Old</a></nav>'), encoding="utf-8")
    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(root)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def names(pairs: list) -> set[str]:
    return {name.lower() for name, _ in pairs}


def test_a_real_sync_records_headers_and_redirects(site: str, tmp_path: Path):
    archive_path = tmp_path / "site.sqlite"
    assert main(["sync", site + "/index.html", "--archive", str(archive_path),
                 "--user-agent", f"Bot/1 ({CONTACT})", *QUIET]) == 0
    with open_archive(archive_path) as archive:
        pages = archive.pages_with_status("current")
        assert len(pages) == 3
        for page in pages:
            version = archive.newest_version(page.id)
            assert version.status_code == 200
            assert version.record_id.startswith("urn:uuid:")
            assert version.request_url.startswith(site)
            assert "content-type" in names(version.headers)
            assert "set-cookie" not in names(version.headers)
            assert not {"cookie", "user-agent"} & names(version.request_headers)
            assert version.request_headers  # the browser's other headers are kept
        files = [archive.newest_asset_version(f"{site}/{name}")
                 for name in ("style.css", "logo.svg", "app.js")]
        for file in files:
            assert file.sha256 is not None
            assert "set-cookie" not in names(file.raw_headers)
            assert "content-type" in names(file.raw_headers)
            assert "content-type" in file.headers
            assert not {"cookie", "user-agent"} & names(file.request_headers)
            assert file.record_id.startswith("urn:uuid:")

        (redirect,) = archive.redirects()
        assert redirect.request_url == site + "/old.html"
        assert redirect.target == site + "/a.html"
        assert redirect.status_code == 301
        assert "location" in names(redirect.headers)
        assert "set-cookie" not in names(redirect.headers)

        tables = [r[0] for r in archive.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name != 'blob'")]
        for table in tables:
            for row in archive.db.execute(f"SELECT * FROM {table}"):
                text = "|".join(map(str, tuple(row)))
                assert CONTACT not in text, table
                assert "secret-token" not in text, table

        info = archive.run_info(archive.last_run("sync"))
        assert info["custom_user_agent"] is True
        assert info["browser"].startswith("Chromium ") and len(info["browser"]) > 9
        assert info["tool"].startswith("sitepdf ")
