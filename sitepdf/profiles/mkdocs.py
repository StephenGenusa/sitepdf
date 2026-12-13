"""MkDocs sites with the Material theme, e.g., docs.astral.sh/uv, and Zensical sites."""
from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile, no_excludes
from sitepdf.sidebar import NavNode
from sitepdf.urls import try_raw

HIDE_CSS = """
[data-md-component=announce], .md-banner, .md-header, .md-tabs, .md-sidebar,
.md-footer, .md-dialog, .md-top, .md-consent { display: none !important; }
.md-main__inner { margin-top: 0 !important; }
.md-content { max-width: 100% !important; margin: 0 !important; }
"""


def _own_link(li):
    """The item's own page link: directly in the li, or in its section header."""
    link = li.find("a", class_="md-nav__link", recursive=False)
    if link is None:
        box = li.find("div", class_="md-nav__container", recursive=False)
        link = box.find("a", class_="md-nav__link") if box is not None else None
    return link


def _parse_items(ul, base_url: str) -> list[NavNode]:
    nodes = []
    for li in ul.find_all("li", class_="md-nav__item", recursive=False):
        link = _own_link(li)
        label = li.find("label", class_="md-nav__link", recursive=False)
        source = link if link is not None else label
        title = source.get_text(" ", strip=True) if source is not None else ""
        href = link.get("href", "") if link is not None else ""
        if href.startswith("#"):
            continue  # a heading on the current page, not a page
        url = try_raw(href, base=base_url) if href else None
        children = []
        # the current page's own headings sit in a secondary nav; skip them
        sub = li.find("nav", class_="md-nav", recursive=False)
        if sub is not None and "md-nav--secondary" not in sub.get("class", []):
            inner = sub.find("ul", class_="md-nav__list", recursive=False)
            if inner is not None:
                children = _parse_items(inner, base_url)
        if title:
            nodes.append(NavNode(title=title, url=url, children=children))
    return nodes


def parse_sidebar(html: str, base_url: str) -> list[NavNode]:
    soup = BeautifulSoup(html, "lxml")
    nav = soup.select_one("nav.md-nav--primary")
    root = nav.find("ul", class_="md-nav__list", recursive=False) if nav else None
    return [] if root is None else _parse_items(root, base_url)


MKDOCS = Profile(
    name="mkdocs",
    generator_prefix="mkdocs",
    content_selector="article",
    hide_css=HIDE_CSS,
    static_content=True,
    expand_js=None,  # Material keeps the whole navigation in the HTML
    parse_sidebar=parse_sidebar,
    default_excludes=no_excludes,
    other_generators=("zensical",),  # the successor of Material, same markup
)
