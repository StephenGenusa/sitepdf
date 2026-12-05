"""Sync a local site, change it, and print it after the server is gone."""
import functools
import http.server
import os
import shutil
import threading
import time
from collections import Counter
from pathlib import Path

import pymupdf
import pytest

from site_pdf import main
from sitepdf.archive import now_iso, open_archive

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).parent.parent / "fixtures" / "site"
QUIET = ["--delay", "0", "--check-delay", "0", "--jitter", "0"]


class Server:
    def __init__(self, root: Path):
        self.requests: list[tuple[str, int]] = []
        log = self.requests

        class Handler(http.server.SimpleHTTPRequestHandler):
            def send_response(self, code, message=None):
                log.append((self.path.split("?", 1)[0], code))
                super().send_response(code, message)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(Handler, directory=str(root)))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def take(self) -> list[tuple[str, int]]:
        taken = list(self.requests)
        self.requests.clear()
        return taken

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def touch_later(path: Path) -> None:
    """Move mtime forward so Last-Modified changes within the same second."""
    later = time.time() + 120
    os.utime(path, (later, later))


def toc_titles(path: Path) -> list[str]:
    with pymupdf.open(str(path)) as doc:
        return [t[1] for t in doc.get_toc()]


def page_count(path: Path) -> int:
    with pymupdf.open(str(path)) as doc:
        return doc.page_count


def test_sync_change_delete_and_print_offline(tmp_path: Path):
    root = tmp_path / "site"
    shutil.copytree(FIXTURE, root)
    server = Server(root)
    archive_path = tmp_path / "site.sqlite"
    url = server.base + "/index.html"
    common = ["--archive", str(archive_path), *QUIET]
    try:
        # 1. first sync: every file is requested exactly once
        assert main(["sync", url, *common]) == 0
        first = Counter(path for path, _ in server.take())
        for path in ("/index.html", "/a.html", "/b.html", "/style.css",
                     "/logo.svg", "/app.js", "/data.json"):
            assert first[path] == 1, (path, first)
        assert all(n == 1 for n in first.values()), first

        # 2. nothing changed: only page requests, no other files
        assert main(["sync", url, *common]) == 0
        second = server.take()
        paths = Counter(path for path, _ in second)
        assert paths["/index.html"] == 1 and paths["/a.html"] == 1
        assert paths["/b.html"] == 1
        for path in ("/style.css", "/logo.svg", "/app.js", "/data.json"):
            assert path not in paths, second
        statuses = dict(second)
        assert statuses["/a.html"] == 304 and statuses["/b.html"] == 304

        # archive times have one-second steps; keep the mark apart from both syncs
        time.sleep(1.1)
        mark = now_iso()
        time.sleep(1.1)

        # 3. page A changes: one new version
        page_a = root / "a.html"
        page_a.write_text(page_a.read_text(encoding="utf-8").replace(
            "<h1>Page A</h1><p>First version of page A.</p>",
            "<h1>Page A, revised</h1><p>Second version of page A.</p>"),
            encoding="utf-8")
        touch_later(page_a)
        assert main(["sync", url, *common]) == 0
        server.take()

        # 4. page B is removed: marked deleted
        (root / "b.html").unlink()
        assert main(["sync", url, *common]) == 0
        server.take()
    finally:
        server.stop()

    with open_archive(archive_path) as archive:
        a = archive.get_page(server.base + "/a.html")
        assert archive.db.execute("SELECT COUNT(*) FROM page_version WHERE page_id=?",
                                  (a.id,)).fetchone()[0] == 2
        assert archive.newest_version(a.id).title == "Page A, revised"
        assert archive.get_page(server.base + "/b.html").status == "deleted"

    # 5. the server is gone; printing uses only the archive
    output = tmp_path / "site.pdf"
    assert main(["render", url, "--archive", str(archive_path),
                 "--work-dir", str(tmp_path / "work"), "--output", str(output)]) == 0
    with pymupdf.open(str(output)) as doc:
        titles = [t[1] for t in doc.get_toc()]
        text = "".join(page.get_text() for page in doc)
    assert "Page A, revised" in titles
    assert "Page B" not in titles
    assert "loaded by script" in text  # the script's data came from the archive

    render_args = ["render", url, "--archive", str(archive_path),
                   "--work-dir", str(tmp_path / "work")]
    full_pages = page_count(output)

    # 6. deleted pages: B comes back in its own section
    with_deleted = tmp_path / "deleted.pdf"
    assert main([*render_args, "--include-deleted", "--output", str(with_deleted)]) == 0
    titles = toc_titles(with_deleted)
    assert "Deleted pages" in titles
    assert page_count(with_deleted) > full_pages
    assert any(t.startswith("Page B (deleted ") for t in titles), titles

    # 7. as of the mark: A's first version and B, which was not deleted yet
    snapshot = tmp_path / "asof.pdf"
    assert main([*render_args, "--as-of", mark, "--output", str(snapshot)]) == 0
    titles = toc_titles(snapshot)
    assert "Page A" in titles and "Page A, revised" not in titles
    assert "Page B" in titles
    assert "Deleted pages" not in titles
    assert page_count(snapshot) >= 1

    # 8. since the mark: only A changed; with --include-deleted, B is added
    changes = tmp_path / "since.pdf"
    assert main([*render_args, "--since", mark, "--output", str(changes)]) == 0
    # the fixture has no sidebar, so A sits under the "Other pages" header
    assert toc_titles(changes) == ["Other pages", "[updated] Page A, revised"]
    assert page_count(changes) < full_pages
    changes_deleted = tmp_path / "since-deleted.pdf"
    assert main([*render_args, "--since", mark, "--include-deleted",
                 "--output", str(changes_deleted)]) == 0
    titles = toc_titles(changes_deleted)
    assert "[updated] Page A, revised" in titles
    assert any(t.startswith("Page B (deleted ") for t in titles), titles

    # 9. since the last PDF: nothing changed, so nothing is written
    unchanged = tmp_path / "since-last.pdf"
    assert main([*render_args, "--since", "last", "--output", str(unchanged)]) == 0
    assert not unchanged.exists()

    # 10. one worker prints the same PDF as four
    one = tmp_path / "one-worker.pdf"
    assert main([*render_args, "--workers", "1", "--force", "--output", str(one)]) == 0
    assert page_count(one) == full_pages
    assert toc_titles(one) == toc_titles(output)
