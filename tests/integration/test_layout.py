"""Side-by-side columns that would each run past a printed page are stacked before printing."""
import pytest
from playwright.sync_api import sync_playwright

from sitepdf.layout import paper_width, stack_tall_columns

pytestmark = pytest.mark.integration

LINKS = "".join(f"<p>Link {i}</p>" for i in range(80))
# text that wraps: at full width it takes far fewer lines than in a narrow column
TEXT = "<p>" + " ".join(f"word{i} reflows when the column gets wider." for i in range(400)) + "</p>"

PAGE = f"""<html><body style="margin:0">
<aside id="nav" style="float:left;width:150px">{LINKS}</aside>
<div id="content" style="margin-left:160px">
  <div id="grid" style="display:grid;grid-template-columns:1fr 1fr 1fr">
    <div id="g1">{TEXT}</div><div id="g2">{TEXT}</div><div id="g3">short</div>
  </div>
  <div id="flex" style="display:flex">
    <div id="f1" style="width:30%">{TEXT}</div><div id="f2" style="width:70%">{TEXT}</div>
  </div>
  <table id="layout"><tr><td id="t1" style="width:33%">{TEXT}</td><td>{TEXT}</td></tr></table>
  <div id="cards" style="display:flex;flex-wrap:wrap">
    {"".join(f'<div style="width:200px;height:1200px">card {i}</div>' for i in range(9))}
  </div>
  <div id="gallery" style="display:flex;flex-wrap:wrap">
    {"".join(f'<div style="width:100px;height:100px">img {i}</div>' for i in range(30))}
  </div>
  <table id="data">{"".join(f"<tr><td>{i}</td><td>row {i}</td></tr>" for i in range(200))}</table>
</div></body></html>"""


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture(scope="module")
def page(browser):
    page = browser.new_page()
    page.set_content(PAGE)
    page.stacked = stack_tall_columns(page, "#content", margin="0.5in", zoom=1.0)
    yield page
    page.close()


def display(page, selector):
    return page.eval_on_selector(selector, "e => getComputedStyle(e).display")


def test_grid_and_flex_of_tall_narrow_columns_are_stacked(page):
    assert display(page, "#grid") == "block"
    assert display(page, "#flex") == "block"
    width = page.eval_on_selector("#content", "e => e.getBoundingClientRect().width")
    assert page.eval_on_selector("#f1", "e => e.getBoundingClientRect().width") > 0.9 * width


def test_layout_table_cells_are_stacked(page):
    assert display(page, "#t1") == "block"


def test_short_items_and_data_tables_are_left_alone(page):
    assert display(page, "#gallery") == "flex"
    assert display(page, "#cards") == "flex"  # tall fixed-width cards would only get longer
    assert display(page, "#data") == "table"


def test_columns_outside_the_content_are_left_alone(page):
    assert page.eval_on_selector("#nav", "e => getComputedStyle(e).float") == "left"


def test_reports_what_it_stacked(page):
    assert page.stacked == 3


def test_whole_body_content_is_never_restacked(browser):
    page = browser.new_page()
    page.set_content(PAGE)
    assert stack_tall_columns(page, "body", margin="0.5in", zoom=1.0) == 0
    page.close()


def test_paper_width():
    # Letter is 8.5in at 96 px per inch; the margins come off both sides
    assert paper_width("0.5in", 1.0) == 720
    assert paper_width("1cm", 1.0) == round(816 - 2 * 96 / 2.54)
    assert paper_width("0.5in", 0.5) == 1440  # a smaller scale lays out wider


def test_mediawiki_prints_only_the_article_area(browser):
    from sitepdf.profiles.mediawiki import HIDE_CSS
    page = browser.new_page()
    page.set_content("""<html><body><div id="wrap"><div id="content"><h1>Title</h1>
      <p id="text">Article</p></div><div id="sidebar">menu</div></div>
      <footer id="host-footer">Our network</footer></body></html>""")
    page.add_style_tag(content=HIDE_CSS)
    visible = lambda sel: page.eval_on_selector(sel, "e => e.getClientRects().length > 0")
    assert visible("#content") and visible("#text") and visible("#wrap")
    assert not visible("#host-footer") and not visible("#sidebar")
    page.close()



def test_mediawiki_hides_fundraising_banners(browser):
    # CentralNotice puts banners, fundraising included, in #centralNotice; some
    # large ones float fixed over the page or are added outside the article
    from sitepdf.profiles.mediawiki import HIDE_CSS
    page = browser.new_page()
    page.set_content("""<html><body><div id="content">
      <div id="siteNotice"><div id="centralNotice">
        <div class="frb" style="position:fixed;bottom:0;left:0;right:0">Please donate</div>
      </div></div>
      <h1 id="firstHeading">Article</h1><p id="text">Text</p></div>
      <div id="frb-overlay" style="position:fixed;inset:0">Support Wikipedia</div>
      </body></html>""")
    page.add_style_tag(content=HIDE_CSS)
    visible = lambda sel: page.eval_on_selector(sel, "e => e.getClientRects().length > 0")
    assert visible("#text")
    assert not visible(".frb") and not visible("#frb-overlay")
    assert "donate" not in page.inner_text("body").lower()
    page.close()
