"""Printing keeps the stacked layout only when it gives fewer pages."""
import pytest

from tests.integration.test_layout import TEXT

pytestmark = pytest.mark.integration


def _archived(tmp_path, html: bytes):
    from sitepdf.archive import open_archive
    path = tmp_path / "s.sqlite"
    with open_archive(path) as archive:
        run = archive.start_run("sync")
        page = archive.ensure_page("https://e.com/docs/a")
        archive.save_capture(page.id, run, html=html, content_hash="a",
                             final_url="https://e.com/docs/a", title="A", files=[])
        return path, archive.newest_version(page.id)


def _pages(path) -> int:
    import pymupdf
    with pymupdf.open(str(path)) as doc:
        return doc.page_count


@pytest.mark.parametrize("name, body", [
    ("columns", f'<div id="content"><div style="display:grid;grid-template-columns:1fr 1fr 1fr">'
                f'<div>{TEXT}</div><div>{TEXT}</div><div>short</div></div></div>'),
    ("cards", '<div id="content"><div style="display:flex;flex-wrap:wrap">'
              + "".join('<div style="width:200px;height:1200px">card</div>' for _ in range(9))
              + "</div></div>"),
], ids=["columns", "cards"])
def test_printing_keeps_whichever_layout_has_fewer_pages(tmp_path, name, body):
    from sitepdf.replay import replay_worker
    path, version = _archived(tmp_path, f"<html><body>{body}</body></html>".encode())
    counts = {}
    for selector in ("", "#content"):
        out = tmp_path / f"{name}{selector.strip('#')}.pdf"
        with replay_worker(path, zoom=1.0, margin="0.5in", hide_css="",
                           content_selector=selector) as render:
            render(version, out)
        counts[selector] = _pages(out)
        assert not list(tmp_path.glob("*.stacked.pdf"))  # the spare print is cleaned up
    assert counts["#content"] <= counts[""]
    if name == "columns":
        assert counts["#content"] < counts[""]
