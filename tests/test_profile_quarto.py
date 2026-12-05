from pathlib import Path

from sitepdf.profiles.quarto import QUARTO
from sitepdf.sidebar import count_links

parse_sidebar = QUARTO.parse_sidebar

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "https://quarto.example/notes/"


def load_tree():
    html = (FIXTURES / "sidebar_sample.html").read_text(encoding="utf-8")
    return parse_sidebar(html, base_url=BASE)


def test_top_level_items_in_order():
    tree = load_tree()
    assert [n.title for n in tree] == ["K8s", "Docker"]


def test_collapsed_section_children_are_read_without_expanding():
    tree = load_tree()
    k8s = tree[0]
    assert [c.title for c in k8s.children] == ["Intro to K8s", "Tools"]
    assert k8s.children[0].url == "https://quarto.example/notes/k8s/intro_k8s.html"


def test_section_header_without_page_has_none_url():
    tree = load_tree()
    assert tree[0].url is None  # K8s header href is "#"


def test_section_header_with_page_keeps_url():
    tools = load_tree()[0].children[1]
    assert tools.url == "https://quarto.example/notes/k8s/tools/index.html"
    assert [c.title for c in tools.children] == ["kubectl"]


def test_malformed_href_gives_node_without_url():
    html = ('<nav id="quarto-sidebar"><ul><li class="sidebar-item">'
            '<div class="sidebar-item-container"><a href="http://[bad">Bad</a>'
            '</div></li></ul></nav>')
    nodes = parse_sidebar(html, base_url=BASE)
    assert [(n.title, n.url) for n in nodes] == [("Bad", None)]


def test_count_links():
    assert count_links(load_tree()) == 4  # intro, tools index, kubectl, docker


def test_a_large_sidebar_parses_to_a_real_tree():
    html = (FIXTURES / "quarto_large.html").read_text(encoding="utf-8")
    tree = parse_sidebar(html, base_url=BASE)
    assert count_links(tree) >= 20
    urls = []

    def collect(nodes):
        for n in nodes:
            if n.url:
                urls.append(n.url)
            collect(n.children)

    collect(tree)
    assert all(u.startswith("https://quarto.example/notes") for u in urls)
