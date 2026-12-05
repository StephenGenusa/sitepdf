"""An archived page's cookie notice is clicked away when it is printed."""
from pathlib import Path

import pymupdf
import pytest

from sitepdf.archive import open_archive
from sitepdf.replay import replay_worker

pytestmark = pytest.mark.integration

PAGE = b"""<html><body><main><h1>Install guide</h1><p>Run the installer.</p></main>
<div id="banner" role="dialog" style="position:fixed;bottom:0;left:0;right:0;background:#fff">
  <p>We use cookies to improve your experience.</p>
  <button id="no">Reject all</button><button id="yes">Accept all</button>
</div>
<script>
  for (const id of ["no", "yes"])
    document.getElementById(id).onclick = () => document.getElementById("banner").remove();
</script></body></html>"""


def print_page(tmp_path: Path, consent: str) -> str:
    path = tmp_path / "s.sqlite"
    with open_archive(path) as archive:
        run = archive.start_run("sync")
        page = archive.ensure_page("https://e.com/docs/a")
        archive.save_capture(page.id, run, html=PAGE, content_hash="a",
                             final_url="https://e.com/docs/a", title="A", files=[])
        version = archive.newest_version(page.id)
    out = tmp_path / f"{consent}.pdf"
    with replay_worker(path, zoom=1.0, margin="0", hide_css="", consent=consent) as render:
        render(version, out)
    with pymupdf.open(str(out)) as doc:
        return doc[0].get_text()


def test_cookie_notice_is_gone_from_the_printed_page(tmp_path: Path):
    text = print_page(tmp_path, "reject")
    assert "Install guide" in text
    assert "We use cookies" not in text


def test_off_keeps_the_notice(tmp_path: Path):
    assert "We use cookies" in print_page(tmp_path, "off")
