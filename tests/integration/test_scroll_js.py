"""The scroll script loads lazy images, including ones that only name their source in data-*."""
import pytest
from playwright.sync_api import sync_playwright

from sitepdf.browser import SCROLL_JS

pytestmark = pytest.mark.integration

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")

PAGE = """<html><body style="margin:0">
<div style="height:5000px">tall</div>
<img id="a" data-src="https://e.com/a.png">
<img id="b" data-lazy-src="https://e.com/b.png">
<picture><source id="s" data-srcset="https://e.com/c.png"><img id="c"></picture>
<img id="d" loading="lazy" src="https://e.com/d.png">
<img id="e" src="https://e.com/e.png" data-src="https://e.com/other.png">
<script>
  window.positions = [];
  addEventListener("scroll", () => positions.push(scrollY));
</script>
</body></html>"""


@pytest.fixture(scope="module")
def page():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 800, "height": 600})
        page.requested = []

        def handle(route, request):
            page.requested.append(request.url)
            if request.url.endswith(".png"):
                route.fulfill(status=200, body=PNG, content_type="image/png")
            else:
                route.fulfill(status=200, body=PAGE, content_type="text/html")

        page.route("**/*", handle)
        page.goto("https://e.com/docs/a")
        page.evaluate(SCROLL_JS)
        yield page
        browser.close()


def test_data_src_images_are_requested(page):
    assert "https://e.com/a.png" in page.requested
    assert "https://e.com/b.png" in page.requested


def test_picture_sources_get_their_srcset(page):
    assert page.eval_on_selector("#s", "s => s.getAttribute('srcset')") == \
        "https://e.com/c.png"


def test_lazy_images_become_eager(page):
    assert page.eval_on_selector("#d", "i => i.loading") == "eager"
    assert "https://e.com/d.png" in page.requested


def test_a_real_src_is_left_alone(page):
    assert page.eval_on_selector("#e", "i => i.getAttribute('src')") == \
        "https://e.com/e.png"


def test_scroll_steps_overlap(page):
    positions = page.evaluate("positions")
    height = page.evaluate("innerHeight")
    downward = [y for y in positions if y > 0]
    assert len(downward) > 5
    steps = [b - a for a, b in zip([0] + downward, downward) if b > a]
    assert max(steps) <= 0.75 * height
    assert page.evaluate("scrollY") == 0  # back at the top for printing
