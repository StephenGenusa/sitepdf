"""Docusaurus sites, e.g., vllm-sr.ai."""
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile
from sitepdf.sidebar import NavNode
from sitepdf.urls import try_raw

# folder names Docusaurus uses for other doc versions, e.g., next, v0.3, 2.1
VERSION_DIR = r"(next|v?\d+(\.\d+)*)"

# Docusaurus leaves collapsed categories' children out of the DOM, so open
# them round by round until none are left. A category with its own page has
# a separate caret button; clicking the link itself would navigate away.
EXPAND_JS = """
async () => {
  for (let round = 0; round < 10; round++) {
    const items = document.querySelectorAll(
      '.theme-doc-sidebar-menu .menu__list-item--collapsed');
    if (items.length === 0) return round;
    for (const li of items) {
      const box = li.querySelector(':scope > .menu__list-item-collapsible');
      if (!box) continue;
      const target = box.querySelector('button.menu__caret')
        || box.querySelector('a.menu__link--sublist');
      if (target) target.click();
    }
    await new Promise(r => setTimeout(r, 300));
  }
  return 10;
}
"""

HIDE_CSS = """
.theme-announcement-bar, nav.navbar, .theme-doc-sidebar-container,
.theme-doc-toc-desktop, .theme-doc-toc-mobile, .theme-doc-breadcrumbs,
.theme-doc-footer, .theme-edit-this-page, .pagination-nav, footer.footer,
.theme-back-to-top-button { display: none !important; }
main .col { max-width: 100% !important; flex: 0 0 100% !important; }
"""


def _parse_items(ul, base_url: str) -> list[NavNode]:
    nodes = []
    for li in ul.find_all("li", class_="menu__list-item", recursive=False):
        box = li.find("div", class_="menu__list-item-collapsible", recursive=False)
        link = (box or li).find("a", class_="menu__link", recursive=False)
        if link is None:
            continue
        title = link.get_text(strip=True)
        href = link.get("href", "")
        url = None
        if href and not href.startswith("#"):
            url = try_raw(href, base=base_url)
        sub = li.find("ul", class_="menu__list", recursive=False)
        children = _parse_items(sub, base_url) if sub is not None else []
        if title:
            nodes.append(NavNode(title=title, url=url, children=children))
    return nodes


def parse_sidebar(html: str, base_url: str) -> list[NavNode]:
    soup = BeautifulSoup(html, "lxml")
    root = soup.find("ul", class_="theme-doc-sidebar-menu")
    return [] if root is None else _parse_items(root, base_url)


def default_excludes(start_url: str, html: str, scope_prefix: str) -> list[str]:
    excludes = [rf"^https?://[^/]+{re.escape(scope_prefix)}{VERSION_DIR}(/|$)"]
    current = urlsplit(start_url).path
    soup = BeautifulSoup(html, "lxml")
    for link in soup.find_all("link", rel="alternate", hreflang=True):
        if link["hreflang"] == "x-default":
            continue
        alt = urlsplit(link.get("href", "")).path
        # /zh-Hans/docs/intro vs /docs/intro gives the language prefix /zh-Hans
        if current and alt != current and alt.endswith(current):
            locale = alt[: -len(current)].rstrip("/")
            if locale:
                excludes.append(rf"^https?://[^/]+{re.escape(locale)}(/|$)")
    return list(dict.fromkeys(excludes))


DOCUSAURUS = Profile(
    name="docusaurus",
    generator_prefix="docusaurus",
    content_selector="article",
    hide_css=HIDE_CSS,
    static_content=True,
    expand_js=EXPAND_JS,
    parse_sidebar=parse_sidebar,
    default_excludes=default_excludes,
)
