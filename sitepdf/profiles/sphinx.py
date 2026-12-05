"""Sphinx sites, e.g., docs.python.org and packaging.python.org."""
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile
from sitepdf.sidebar import NavNode

# The full table of contents is the root page's toctree. Python keeps it in
# contents.html instead, so fetch that when this page has no toctree. Only the
# toctree is copied in, as hidden HTML: the whole page holds </script> tags
# that would cut a script element short when the page is read back.
EXPAND_JS = """
async () => {
  if (document.querySelector('.toctree-wrapper')) return 0;
  try {
    const response = await fetch('contents.html');
    if (!response.ok) return 0;
    const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
    const trees = [...doc.querySelectorAll('.toctree-wrapper')];
    if (trees.length === 0) return 0;
    const holder = document.createElement('div');
    holder.hidden = true;
    holder.id = 'sitepdf-sphinx-toc';
    holder.dataset.base = response.url;
    holder.innerHTML = trees.map(t => t.outerHTML).join('');
    document.body.appendChild(holder);
    return 1;
  } catch (e) { return 0; }
}
"""

# the classic theme (docs.python.org), then Furo and Read the Docs additions
HIDE_CSS = """
div.related, div.sphinxsidebar, div.footer, div.mobile-nav, #outdated-warning,
.version_switcher_placeholder, .headerlink { display: none !important; }
div.bodywrapper { margin: 0 !important; }
div.body { max-width: none !important; }
.back-to-top, .skip-to-content, .mobile-header, .sidebar-drawer, .toc-drawer,
.related-pages, .announcement, readthedocs-flyout, readthedocs-notification,
.rst-versions { display: none !important; }
"""


def _items(ul, base_url: str) -> list[NavNode]:
    nodes = []
    for li in ul.find_all("li", recursive=False):
        link = li.find("a", recursive=False)
        sub = li.find("ul", recursive=False)
        children = _items(sub, base_url) if sub is not None else []
        href = link.get("href", "") if link is not None else ""
        if not href or "#" in href:
            nodes.extend(children)  # a section inside a page, not a page
            continue
        title = link.get_text(" ", strip=True)
        if title:
            nodes.append(NavNode(title=title, url=urljoin(base_url, href),
                                 children=children))
    return nodes


def _toctree(soup, base_url: str) -> list[NavNode]:
    nodes = []
    for wrapper in soup.select(".toctree-wrapper"):
        root = wrapper.find("ul")
        if root is not None:
            nodes.extend(_items(root, base_url))
    return nodes


def _furo_tree(tree, base_url: str) -> list[NavNode]:
    """Furo's sidebar: captions, each followed by a list of pages."""
    nodes: list[NavNode] = []
    section = None
    for child in tree.find_all(["p", "ul"], recursive=False):
        if child.name == "p":
            section = NavNode(title=child.get_text(" ", strip=True), url=None)
            nodes.append(section)
        else:
            items = _items(child, base_url)
            (section.children if section is not None else nodes).extend(items)
    return [n for n in nodes if n.url is not None or n.children]


def parse_sidebar(html: str, base_url: str) -> list[NavNode]:
    soup = BeautifulSoup(html, "lxml")
    holder = soup.find(id="sitepdf-sphinx-toc")
    if holder is not None:
        return _toctree(holder, holder.get("data-base") or base_url)
    nodes = _toctree(soup, base_url)
    if not nodes:
        # Furo hides the root toctree but keeps the whole outline in its sidebar
        tree = soup.select_one(".sidebar-tree")
        if tree is not None:
            nodes = _furo_tree(tree, base_url)
    return nodes


def default_excludes(start_url: str, html: str, scope_prefix: str) -> list[str]:
    root = re.escape(scope_prefix)
    # Sphinx keeps page sources, example downloads, images and theme files in
    # these folders; none of them is a page. Python's docs also link every page
    # to its own "Improve this page" form.
    return [rf"^https?://[^/]+{root}(genindex[^/]*|search)\.html$",
            rf"^https?://[^/]+{root}_(sources|downloads|images|static)/",
            rf"^https?://[^/]+{root}improve-page"]


SPHINX = Profile(
    name="sphinx",
    generator_prefix="sphinx",
    content_selector="[role=main]",
    hide_css=HIDE_CSS,
    static_content=True,
    expand_js=EXPAND_JS,
    parse_sidebar=parse_sidebar,
    default_excludes=default_excludes,
    markers=("_static/documentation_options.js",),
)
