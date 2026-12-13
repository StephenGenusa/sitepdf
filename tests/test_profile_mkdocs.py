from pathlib import Path

from sitepdf.profiles import PROFILES, detect_profile
from sitepdf.profiles.mkdocs import MKDOCS

FIXTURES = Path(__file__).parent / "fixtures"
START = "https://docs.astral.sh/uv/"


def html() -> str:
    return (FIXTURES / "mkdocs_sample.html").read_text(encoding="utf-8")


def tree():
    return MKDOCS.parse_sidebar(html(), START)


def test_detected_from_generator():
    assert detect_profile(html()) is MKDOCS
    assert PROFILES["mkdocs"] is MKDOCS


def test_zensical_is_detected_as_mkdocs():
    page = '<html><head><meta name="generator" content="Zensical 0.1.0"></head></html>'
    assert detect_profile(page) is MKDOCS


def test_top_level_items_skip_the_page_table_of_contents():
    nodes = tree()
    assert [n.title for n in nodes] == ["Introduction", "Getting started", "GitHub"]
    intro = nodes[0]
    assert intro.url == "https://docs.astral.sh/uv/"
    assert intro.children == []  # "#highlights" is a heading on this page, not a page


def test_section_with_its_own_page_and_a_group_without_one():
    section = tree()[1]
    assert section.url == "https://docs.astral.sh/uv/getting-started/"
    assert [c.title for c in section.children] == ["Installation", "Integrations"]
    group = section.children[1]
    assert group.url is None
    assert [(c.title, c.url) for c in group.children] == [
        ("Docker", "https://docs.astral.sh/uv/guides/integration/docker/")]


def test_missing_nav_gives_no_nodes():
    assert MKDOCS.parse_sidebar("<html><body><article>x</article></body></html>",
                                START) == []


def test_print_settings():
    assert MKDOCS.content_selector == "article"
    assert MKDOCS.static_content is True
    for part in ("[data-md-component=announce]", ".md-header", ".md-sidebar",
                 ".md-footer"):
        assert part in MKDOCS.hide_css
