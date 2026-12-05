import re
from pathlib import Path

from sitepdf.profiles import PROFILES, detect_profile
from sitepdf.profiles.docusaurus import DOCUSAURUS

FIXTURES = Path(__file__).parent / "fixtures"
START = "https://vllm-sr.ai/docs/intro"


def html() -> str:
    return (FIXTURES / "docusaurus_sample.html").read_text(encoding="utf-8")


def tree():
    return DOCUSAURUS.parse_sidebar(html(), START)


def test_detected_from_generator():
    assert detect_profile(html()) is DOCUSAURUS
    assert PROFILES["docusaurus"] is DOCUSAURUS


def test_top_level_items_in_order():
    assert [n.title for n in tree()] == ["Introduction", "FAQ", "Overview",
                                         "Getting Started", "Proposals"]
    assert tree()[0].url == "https://vllm-sr.ai/docs/intro"


def test_expanded_category_children():
    overview = tree()[2]
    assert [c.title for c in overview.children] == ["Why Semantic Routing",
                                                    "System Overview"]
    assert overview.children[1].url == \
        "https://vllm-sr.ai/docs/overview/semantic-router-overview"


def test_category_with_own_page_and_collapsed_child():
    started = tree()[3]
    assert started.url == "https://vllm-sr.ai/docs/installation/"
    plan = started.children[1]
    assert plan.title == "Plan a Deployment"
    assert plan.url == "https://vllm-sr.ai/docs/installation/deployment-options"
    assert plan.children == []  # collapsed: children are not in the HTML


def test_category_without_page_has_none_url():
    assert tree()[4].url is None


def test_default_excludes_versions_and_languages():
    patterns = DOCUSAURUS.default_excludes(START, html(), "/docs/")

    def excluded(url):
        return any(re.search(p, url) for p in patterns)

    assert excluded("https://vllm-sr.ai/docs/next/intro")
    assert excluded("https://vllm-sr.ai/docs/v0.3/intro")
    assert excluded("https://vllm-sr.ai/docs/0.2")
    assert excluded("https://vllm-sr.ai/zh-Hans/docs/intro")
    assert not excluded("https://vllm-sr.ai/docs/installation/agent")
    assert not excluded("https://vllm-sr.ai/docs/next-steps")
    assert not excluded("https://vllm-sr.ai/docs/v-model")


def test_malformed_href_gives_node_without_url():
    page = ('<ul class="theme-doc-sidebar-menu"><li class="menu__list-item">'
            '<a class="menu__link" href="http://[bad">Bad</a></li></ul>')
    nodes = DOCUSAURUS.parse_sidebar(page, "https://vllm-sr.ai/docs/intro")
    assert [(n.title, n.url) for n in nodes] == [("Bad", None)]


def test_profile_settings():
    assert DOCUSAURUS.content_selector == "article"
    assert ".theme-doc-sidebar-container" in DOCUSAURUS.hide_css
    assert "menu__list-item--collapsed" in DOCUSAURUS.expand_js
