"""A cookie notice whose button reloads the page still prints the page, e.g. GitBook."""
import threading
from pathlib import Path

import pymupdf
import pytest

from sitepdf.archive import open_archive
from sitepdf.replay import replay_worker

pytestmark = pytest.mark.integration

# Reject stores the choice and reloads; the reloaded page shows no notice.
RELOADS_ONCE = b"""<html><body><main><h1>Install guide</h1><p>Run the installer.</p></main>
<script>
  if (!document.cookie.includes("consent=")) {
    document.body.insertAdjacentHTML("beforeend",
      '<div id="banner" role="dialog" style="position:fixed;bottom:0;left:0;right:0;background:#fff">'
      + '<p>We use cookies to improve your experience.</p>'
      + '<button id="no">Reject all</button><button id="yes">Accept all</button></div>');
    for (const id of ["no", "yes"])
      document.getElementById(id).onclick = () => {
        document.cookie = "consent=" + id + "; path=/";
        location.reload();
      };
  }
</script></body></html>"""

# The choice is never stored, so the notice is back after every reload.
RELOADS_ALWAYS = b"""<html><body><main><h1>Install guide</h1><p>Run the installer.</p></main>
<div id="banner" role="dialog" style="position:fixed;bottom:0;left:0;right:0;background:#fff">
  <p>We use cookies to improve your experience.</p>
  <button id="no">Reject all</button><button id="yes">Accept all</button>
</div>
<script>
  for (const id of ["no", "yes"])
    document.getElementById(id).onclick = () => location.reload();
</script></body></html>"""

# As RELOADS_ONCE, with an embedded frame far down the page that the browser
# only loads when it is scrolled to. After the reload that frame has no
# document yet, and a script sent to it never answers.
RELOADS_WITH_A_LAZY_FRAME = RELOADS_ONCE.replace(
    b"</main>", b'<div style="height:6000px"></div>'
                b'<iframe loading="lazy" src="https://e.com/embed"></iframe></main>')


def print_page(tmp_path: Path, html: bytes) -> str:
    path = tmp_path / "s.sqlite"
    with open_archive(path) as archive:
        run = archive.start_run("sync")
        page = archive.ensure_page("https://e.com/docs/a")
        archive.save_capture(page.id, run, html=html, content_hash="a",
                             final_url="https://e.com/docs/a", title="A", files=[])
        version = archive.newest_version(page.id)
    out = tmp_path / "a.pdf"
    with replay_worker(path, zoom=1.0, margin="0", hide_css="", consent="reject") as render:
        render(version, out)
    with pymupdf.open(str(out)) as doc:
        return doc[0].get_text()


def test_a_notice_that_reloads_the_page_still_prints_it(tmp_path: Path):
    text = print_page(tmp_path, RELOADS_ONCE)
    assert "Install guide" in text
    assert "We use cookies" not in text


def test_a_notice_that_comes_back_after_the_reload_is_hidden_not_pressed_again(tmp_path: Path):
    text = print_page(tmp_path, RELOADS_ALWAYS)
    assert "Install guide" in text
    assert "We use cookies" not in text


def test_a_frame_not_loaded_yet_after_the_reload_does_not_hang_the_print(tmp_path: Path):
    result = {}

    def work():
        result["text"] = print_page(tmp_path, RELOADS_WITH_A_LAZY_FRAME)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(90)
    assert not thread.is_alive(), "printing hung after the notice reloaded the page"
    assert "Install guide" in result["text"]
    assert "We use cookies" not in result["text"]
