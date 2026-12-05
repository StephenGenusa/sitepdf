from pathlib import Path

from sitepdf.profiles import PROFILES, detect_profile
from sitepdf.profiles.mintlify import MINTLIFY

FIXTURES = Path(__file__).parent / "fixtures"
START = "https://www.anaconda.com/docs/main"


def html() -> str:
    return (FIXTURES / "mintlify_sample.html").read_text(encoding="utf-8")


def tree():
    return MINTLIFY.parse_sidebar(html(), START)


def test_detected_from_generator():
    assert detect_profile(html()) is MINTLIFY
    assert PROFILES["mintlify"] is MINTLIFY


def test_outline_follows_llms_txt_grouped_by_first_folder():
    nodes = tree()
    assert [(n.title, n.url) for n in nodes] == [
        ("Anaconda Documentation", "https://anaconda.com/docs/main"),
        ("Getting Started", None),
        ("Data Science", None)]
    started = nodes[1]
    assert [(c.title, c.url) for c in started.children] == [
        ("What is Anaconda?", "https://anaconda.com/docs/getting-started/main"),
        ("Find your install guide", "https://anaconda.com/docs/getting-started/installation"),
        ("Linux installer",
         "https://anaconda.com/docs/getting-started/anaconda/install/linux-install")]
    assert nodes[2].children[0].url == "https://anaconda.com/docs/data-science/latest/main"


def test_other_sites_and_non_pages_are_left_out():
    urls = [c.url for n in tree() for c in [n, *n.children]]
    assert not any("example.com" in (u or "") for u in urls)
    assert not any((u or "").endswith(".json") for u in urls)


def test_page_without_the_list_gives_no_nodes():
    assert MINTLIFY.parse_sidebar("<html><body></body></html>", START) == []


def test_expand_script_and_print_settings():
    assert "llms.txt" in MINTLIFY.expand_js and "sitepdf-llms" in MINTLIFY.expand_js
    assert MINTLIFY.content_selector == "#content"
    for part in ("#navbar", "#sidebar", "#footer"):
        assert part in MINTLIFY.hide_css
