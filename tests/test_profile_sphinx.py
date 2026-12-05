import re
from pathlib import Path

from sitepdf.profiles import PROFILES, detect_profile
from sitepdf.profiles.sphinx import SPHINX

FIXTURES = Path(__file__).parent / "fixtures"
START = "https://docs.python.org/release/3.15.0/"
BASE = "https://docs.python.org/release/3.15.0/"


def html() -> str:
    return (FIXTURES / "sphinx_sample.html").read_text(encoding="utf-8")


def test_detected_from_its_script_without_a_generator_tag():
    assert detect_profile(html()) is SPHINX
    assert PROFILES["sphinx"] is SPHINX


def test_outline_comes_from_the_fetched_contents_page():
    nodes = SPHINX.parse_sidebar(html(), START)
    assert [(n.title, n.url) for n in nodes] == [
        ("What’s New in Python", BASE + "whatsnew/index.html"),
        ("The Python Tutorial", BASE + "tutorial/index.html"),
        ("PEP Index", "https://peps.python.org/")]
    whatsnew = nodes[0]
    assert [(c.title, c.url) for c in whatsnew.children] == [
        ("What’s new in Python 3.15", BASE + "whatsnew/3.15.html")]
    assert whatsnew.children[0].children == []  # "#summary..." is a section, not a page


def test_links_in_the_fetched_contents_resolve_against_its_own_url():
    # the start page is a folder deeper than contents.html
    nodes = SPHINX.parse_sidebar(html(), "https://docs.python.org/release/3.15.0/sub/page.html")
    assert nodes[0].url == BASE + "whatsnew/index.html"


def test_a_page_with_its_own_toctree_is_used_directly():
    page = """<html><head><script src="_static/documentation_options.js"></script></head>
    <body><div role="main"><div class="toctree-wrapper"><ul>
    <li class="toctree-l1"><a class="reference internal" href="guide/install.html">Install</a></li>
    </ul></div></div></body></html>"""
    nodes = SPHINX.parse_sidebar(page, "https://packaging.python.org/en/latest/")
    assert [(n.title, n.url) for n in nodes] == [
        ("Install", "https://packaging.python.org/en/latest/guide/install.html")]


FURO_PAGE = """<html><head><script src="_static/documentation_options.js"></script></head>
<body><aside class="sidebar-drawer"><div class="sidebar-tree">
  <p class="caption" role="heading"><span class="caption-text">Tutorials</span></p>
  <ul>
    <li class="toctree-l1 has-children"><a class="reference internal" href="tutorials/">Tutorials</a>
      <input class="toctree-checkbox" type="checkbox"><label></label>
      <ul><li class="toctree-l2"><a class="reference internal" href="tutorials/installing/">Installing</a></li></ul>
    </li>
  </ul>
  <p class="caption" role="heading"><span class="caption-text">Guides</span></p>
  <ul><li class="toctree-l1"><a class="reference internal" href="guides/tool/">Tool recommendations</a></li></ul>
</div></aside>
<article role="main"><h1>Python Packaging User Guide</h1></article></body></html>"""


def test_furo_sidebar_is_the_outline_when_the_toctree_is_hidden():
    base = "https://packaging.python.org/en/latest/"
    nodes = SPHINX.parse_sidebar(FURO_PAGE, base)
    assert [(n.title, n.url) for n in nodes] == [("Tutorials", None), ("Guides", None)]
    tutorials = nodes[0].children[0]
    assert (tutorials.title, tutorials.url) == ("Tutorials", base + "tutorials/")
    assert [(c.title, c.url) for c in tutorials.children] == [
        ("Installing", base + "tutorials/installing/")]
    assert nodes[1].children[0].url == base + "guides/tool/"


def test_no_toctree_gives_no_nodes():
    assert SPHINX.parse_sidebar("<html><body></body></html>", START) == []


def test_index_search_and_source_pages_are_excluded():
    excludes = SPHINX.default_excludes(START, html(), "/release/3.15.0/")
    for url in (BASE + "genindex.html", BASE + "genindex-A.html", BASE + "search.html",
                BASE + "_sources/tutorial/index.rst.txt",
                BASE + "_downloads/6dc1f3/tzinfo_examples.py",  # example files
                BASE + "_images/diagram.svg", BASE + "_static/pydoctheme.css",
                BASE + "improve-page.html?pagesource=c-api%2Fcodec.rst",  # one per page
                BASE + "improve-page-nojs.html"):
        assert any(re.search(p, url) for p in excludes), url
    for url in (BASE + "tutorial/index.html", BASE + "library/search.html"):
        assert not any(re.search(p, url) for p in excludes), url


def test_print_settings():
    assert SPHINX.content_selector == "[role=main]"
    assert "contents.html" in SPHINX.expand_js
    for part in ("div.related", "div.sphinxsidebar", "div.footer",  # classic theme
                 ".back-to-top", ".skip-to-content", "readthedocs-flyout"):  # Furo, RTD
        assert part in SPHINX.hide_css
