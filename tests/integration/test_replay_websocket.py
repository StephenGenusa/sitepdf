"""Printing a page that opens a WebSocket must finish, not hang the printing thread."""
import threading
from pathlib import Path

import pymupdf
import pytest

from sitepdf.archive import open_archive
from sitepdf.replay import replay_worker

pytestmark = pytest.mark.integration

PAGE = b"""<html><body><h1>Live page</h1>
<script>const ws = new WebSocket("wss://e.com/live"); ws.onopen = () => ws.send("hi");</script>
</body></html>"""


def test_page_with_a_websocket_prints(tmp_path: Path):
    out = tmp_path / "a.pdf"
    path = tmp_path / "s.sqlite"
    with open_archive(path) as archive:
        run = archive.start_run("sync")
        page = archive.ensure_page("https://e.com/docs/a")
        archive.save_capture(page.id, run, html=PAGE, content_hash="a",
                             final_url="https://e.com/docs/a", title="A", files=[])
        version = archive.newest_version(page.id)
    done = threading.Event()

    def work():
        # each printing thread opens its own archive reader, as render does
        with replay_worker(path, zoom=1.0, margin="0", hide_css="") as render:
            render(version, out)
        done.set()

    threading.Thread(target=work, daemon=True).start()
    assert done.wait(60), "printing hung on the WebSocket"
    with pymupdf.open(str(out)) as doc:
        assert "Live page" in doc[0].get_text()
