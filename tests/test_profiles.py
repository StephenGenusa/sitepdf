import pytest

from sitepdf.profiles import GENERIC, PROFILES, detect_profile, get_profile
from sitepdf.profiles.quarto import QUARTO


def test_detect_quarto_from_generator():
    html = '<html><head><meta name="generator" content="quarto-1.9.38"></head></html>'
    assert detect_profile(html) is QUARTO


def test_detect_unknown_generator_is_generic():
    assert detect_profile('<meta name="generator" content="Hugo 0.120">') is GENERIC
    assert detect_profile("<html><body>no meta</body></html>") is GENERIC


def test_get_profile_by_name():
    assert get_profile("quarto") is QUARTO
    assert get_profile("generic") is GENERIC
    with pytest.raises(ValueError, match="unknown profile"):
        get_profile("nope")


def test_generic_profile_has_no_excludes_and_needs_a_real_sidebar():
    # a nav with only a few page links is a header menu, not a sidebar
    assert GENERIC.parse_sidebar("<nav><a href='/x'>x</a></nav>", "https://e.com/") == []
    assert GENERIC.default_excludes("https://e.com/docs/a", "", "/docs/") == []
    assert GENERIC.content_selector == "body"


GENERIC_PAGE = """<html><body>
<nav class="menu">
  <a href="/docs/">Introduction Poetry is a tool for dependency management and packaging.</a>
  <a href="/docs/basic-usage/">Basic usage For the basic usage introduction we will be installing.</a>
  <a href="/docs/cli/">Commands You have already seen some of the commands you can use here.</a>
  <a href="/docs/a/">A A long description of this page that goes on and on and on.</a>
  <a href="/docs/b/">B A long description of this page that goes on and on and on.</a>
  <a href="/docs/c/">C A long description of this page that goes on and on and on.</a>
  <a href="/blog/">Blog</a>
</nav>
<nav class="sidebar"><ul>
  <li><a href="/docs/">Introduction</a>
    <ul><li><a href="#system-requirements">System requirements</a></li></ul></li>
  <li><a href="/docs/basic-usage/">Basic usage</a></li>
  <li><a href="/docs/cli/">Commands</a>
    <ul><li><a href="/docs/cli/add/">add</a></li></ul></li>
  <li><a href="/docs/a/">A</a></li>
  <li><a href="https://github.com/python-poetry/poetry">GitHub</a></li>
  <li><a href="/docs/b/">B</a></li>
</ul></nav>
<main><h1>Introduction</h1></main>
</body></html>"""


def test_generic_profile_reads_the_nav_with_the_most_short_page_links():
    nodes = GENERIC.parse_sidebar(GENERIC_PAGE, "https://python-poetry.org/docs/")
    assert [n.title for n in nodes] == ["Introduction", "Basic usage", "Commands", "A", "B"]
    assert nodes[0].url == "https://python-poetry.org/docs/"
    assert nodes[0].children == []  # "#system-requirements" is a heading on this page
    assert [(c.title, c.url) for c in nodes[2].children] == [
        ("add", "https://python-poetry.org/docs/cli/add/")]


def test_generic_sidebar_reads_non_link_sections_and_multiple_lists():
    html = """<html><body><nav>
      <h3 id="grp-start">Getting started</h3>
      <ul aria-labelledby="grp-start">
        <li><a href="/docs/install">Install</a></li>
        <li><a href="/docs/quick">Quickstart</a></li>
      </ul>
      <div class="heading">Guides</div>
      <ul>
        <li>
          <button>Tutorials</button>
          <ul>
            <li><a href="/docs/t1">First</a></li>
            <li><a href="/docs/t2">Second</a></li>
          </ul>
        </li>
        <li><a href="/docs/faq">FAQ</a></li>
      </ul>
    </nav></body></html>"""
    nodes = GENERIC.parse_sidebar(html, "https://e.com/docs/")
    assert [n.title for n in nodes] == ["Getting started", "Guides"]
    assert all(n.url is None for n in nodes)
    assert [(c.title, c.url) for c in nodes[0].children] == [
        ("Install", "https://e.com/docs/install"),
        ("Quickstart", "https://e.com/docs/quick"),
    ]
    assert [c.title for c in nodes[1].children] == ["Tutorials", "FAQ"]
    assert nodes[1].children[0].url is None
    assert [(c.title, c.url) for c in nodes[1].children[0].children] == [
        ("First", "https://e.com/docs/t1"),
        ("Second", "https://e.com/docs/t2"),
    ]


def test_quarto_profile_settings():
    assert QUARTO.content_selector == "main"
    assert "#quarto-announcement" in QUARTO.hide_css
    assert set(PROFILES) >= {"quarto", "generic"}
