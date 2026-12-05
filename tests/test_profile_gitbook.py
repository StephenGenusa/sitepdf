import re
from pathlib import Path

from sitepdf.profiles import PROFILES, detect_profile
from sitepdf.profiles.gitbook import GITBOOK

FIXTURES = Path(__file__).parent / "fixtures"
START = "https://unsloth.ai/docs"


def html() -> str:
    return (FIXTURES / "gitbook_sample.html").read_text(encoding="utf-8")


def tree():
    return GITBOOK.parse_sidebar(html(), START)


def test_detected_from_generator():
    assert detect_profile(html()) is GITBOOK
    assert PROFILES["gitbook"] is GITBOOK


def test_sidebar_groups_and_pages_in_order():
    nodes = tree()
    assert [n.title for n in nodes] == ["🦥 Homepage", "✨ Introducing Unsloth Desktop",
                                        "Get Started", "Blog"]
    assert nodes[0].url == "https://unsloth.ai/docs"
    started = nodes[2]
    assert started.url is None  # a group heading, not a page
    assert [c.title for c in started.children] == ["📥 Installation",
                                                   "📒 Unsloth Notebooks"]
    assert started.children[0].url == "https://unsloth.ai/docs/get-started/install"


def test_nested_pages_and_absolute_links():
    install = tree()[2].children[0]
    assert [(c.title, c.url) for c in install.children] == [
        ("Pip Install", "https://unsloth.ai/docs/get-started/install/pip")]
    assert tree()[3].children[0].url == "https://unsloth.ai/docs/blog/dgx-station"


def test_group_heading_keeps_all_its_text():
    page = """<aside data-testid="table-of-contents"><ul>
      <li><div><button><span>⚒️</span><span>Categories</span></button></div>
        <div><ul><li><a href="/toolkit/categories/all">Toolkit Categories</a></li></ul></div>
      </li></ul></aside>"""
    nodes = GITBOOK.parse_sidebar(page, "https://bellingcat.gitbook.io/toolkit")
    assert nodes[0].title == "⚒️ Categories"


def test_missing_sidebar_gives_no_nodes():
    assert GITBOOK.parse_sidebar("<html><body><main>x</main></body></html>", START) == []


def test_translations_are_excluded_by_default():
    excludes = GITBOOK.default_excludes(START, html(), "/docs/")
    for lang in ("fr", "de", "zh"):
        url = f"https://unsloth.ai/docs/{lang}/get-started/install"
        assert any(re.search(p, url) for p in excludes), lang
    for url in ("https://unsloth.ai/docs/get-started/install",
                "https://unsloth.ai/docs/french-guide", "https://unsloth.ai/docs"):
        assert not any(re.search(p, url) for p in excludes), url


def test_print_settings():
    assert GITBOOK.content_selector == "main"
    assert GITBOOK.static_content is True
    for part in ("[data-gb-announcement-banner]", "aside", "footer", "header"):
        assert part in GITBOOK.hide_css


def test_default_excludes_skip_gitbooks_own_endpoints():
    from sitepdf.urls import Scope
    excludes = GITBOOK.default_excludes(START, html(), "/docs/")
    scope = Scope("unsloth.ai", "/docs/", excludes=tuple(excludes))
    for url in ("https://unsloth.ai/docs/~gitbook/mcp", "https://unsloth.ai/docs/~gitbook",
                "https://unsloth.ai/docs/~gitbook/image?url=x"):
        assert not scope.allows(url), url
    for url in ("https://unsloth.ai/docs/get-started/install",
                "https://unsloth.ai/docs/gitbook-tips"):
        assert scope.allows(url), url
