import re
from pathlib import Path

from sitepdf.profiles import PROFILES, detect_profile
from sitepdf.profiles.writerside import WRITERSIDE

FIXTURES = Path(__file__).parent / "fixtures"
START = "https://www.jetbrains.com/help/pycharm/getting-started.html"


def html() -> str:
    return (FIXTURES / "writerside_sample.html").read_text(encoding="utf-8")


def tree():
    return WRITERSIDE.parse_sidebar(html(), START)


def test_detected_from_its_stylesheet_without_a_generator_tag():
    assert detect_profile(html()) is WRITERSIDE
    assert PROFILES["writerside"] is WRITERSIDE


def test_outline_comes_from_the_help_toc_in_order():
    nodes = tree()
    assert [n.title for n in nodes] == ["Getting started", "Running code"]
    started = nodes[0]
    assert started.url == "https://www.jetbrains.com/help/pycharm/getting-started.html"
    assert [c.title for c in started.children] == ["Unified PyCharm overview",
                                                   "Install PyCharm"]
    install = started.children[1]
    assert [(c.title, c.url) for c in install.children] == [
        ("Standalone installation", "https://www.jetbrains.com/help/pycharm/standalone.html")]
    assert nodes[1].url is None  # a group heading without a page
    assert nodes[1].children[0].url == "https://www.jetbrains.com/help/pycharm/run.html"


def test_page_without_the_toc_gives_no_nodes():
    assert WRITERSIDE.parse_sidebar("<html><body></body></html>", START) == []
    bad = '<script type="application/json" id="sitepdf-toc">not json</script>'
    assert WRITERSIDE.parse_sidebar(bad, START) == []


def test_the_expand_script_loads_the_help_toc_into_the_page():
    assert "HelpTOC.json" in WRITERSIDE.expand_js and "sitepdf-toc" in WRITERSIDE.expand_js


def test_old_versions_are_excluded():
    excludes = WRITERSIDE.default_excludes(START, html(), "/help/pycharm/")
    old = "https://www.jetbrains.com/help/pycharm/2024.1/run.html"
    assert any(re.search(p, old) for p in excludes)
    assert not any(re.search(p, "https://www.jetbrains.com/help/pycharm/run.html")
                   for p in excludes)


def test_content_selector():
    assert WRITERSIDE.content_selector == "article"
