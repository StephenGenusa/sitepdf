"""Quarto sites."""
from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile, no_excludes
from sitepdf.sidebar import NavNode
from sitepdf.urls import try_raw


def _parse_item(li, base_url: str) -> NavNode | None:
    container = li.find("div", class_="sidebar-item-container", recursive=False)
    link = container.find("a") if container else li.find("a", recursive=False)
    if link is None:
        return None
    title = link.get_text(strip=True)
    href = link.get("href", "")
    url = None
    if href and not href.startswith("#"):
        url = try_raw(href, base=base_url)
    children = []
    section = li.find("ul", class_="sidebar-section", recursive=False)
    if section is not None:
        children = _parse_list(section, base_url)
    if not title:
        return None
    return NavNode(title=title, url=url, children=children)


def _parse_list(ul, base_url: str) -> list[NavNode]:
    nodes = []
    for li in ul.find_all("li", class_="sidebar-item", recursive=False):
        node = _parse_item(li, base_url)
        if node is not None:
            nodes.append(node)
    return nodes


def parse_sidebar(html: str, base_url: str) -> list[NavNode]:
    soup = BeautifulSoup(html, "lxml")
    nav = soup.find(id="quarto-sidebar")
    if nav is None:
        return []
    root = nav.find("ul")
    if root is None:
        return []
    return _parse_list(root, base_url)


QUARTO = Profile(
    name="quarto",
    generator_prefix="quarto",
    content_selector="main",
    hide_css="#quarto-announcement { display: none !important; }",
    static_content=True,
    # Quarto keeps collapsed links in the HTML; opening them is a safety net
    expand_js=("document.querySelectorAll('#quarto-sidebar .collapse')"
               ".forEach(el => el.classList.add('show'))"),
    parse_sidebar=parse_sidebar,
    default_excludes=no_excludes,
)
