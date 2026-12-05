"""Fallback for sites built by tools without a profile."""
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile, no_excludes
from sitepdf.sidebar import NavNode
from sitepdf.urls import bare_host, try_raw

MIN_LINKS = 5        # fewer page links than this is a header menu, not a sidebar
MAX_TITLE = 60       # sidebar entries are short titles, not descriptions


def _page_url(a, base_url: str, host: str) -> str | None:
    """The link's URL when it points at another page on this site."""
    href = a.get("href", "").strip()
    if not href or href.startswith("#"):
        return None
    url = try_raw(href, base=base_url)
    if url is None or bare_host(urlsplit(url).netloc) != host:
        return None
    return url


def _score(box, base_url: str, host: str) -> int:
    urls = {_page_url(a, base_url, host) for a in box.find_all("a", href=True)
            if len(a.get_text(" ", strip=True)) <= MAX_TITLE}
    urls.discard(None)
    return len(urls)


def _items(ul, base_url: str, host: str) -> list[NavNode]:
    nodes = []
    for li in ul.find_all("li", recursive=False):
        sub = li.find("ul")
        own = [a for a in li.find_all("a", href=True) if sub is None or sub not in a.parents]
        link = own[0] if own else None
        url = _page_url(link, base_url, host) if link is not None else None
        children = _items(sub, base_url, host) if sub is not None else []
        if url is None and not children:
            continue  # an anchor on this page or a link to another site
        title = link.get_text(" ", strip=True) if link is not None else ""
        if title:
            nodes.append(NavNode(title=title, url=url, children=children))
    return nodes


def parse_sidebar(html: str, base_url: str) -> list[NavNode]:
    """Use the nav or aside with the most short links to this site's pages."""
    soup = BeautifulSoup(html, "lxml")
    host = bare_host(urlsplit(base_url).netloc)
    best, best_score = None, 0
    for box in soup.find_all(["nav", "aside"]):
        score = _score(box, base_url, host)
        if score > best_score:
            best, best_score = box, score
    if best is None or best_score < MIN_LINKS:
        return []
    root = best.find("ul")
    if root is not None:
        return _items(root, base_url, host)
    nodes, seen = [], set()
    for a in best.find_all("a", href=True):
        url = _page_url(a, base_url, host)
        title = a.get_text(" ", strip=True)
        if url and title and len(title) <= MAX_TITLE and url not in seen:
            seen.add(url)
            nodes.append(NavNode(title=title, url=url))
    return nodes


GENERIC = Profile(
    name="generic",
    generator_prefix=None,
    content_selector="body",
    hide_css="",
    static_content=True,
    expand_js=None,
    parse_sidebar=parse_sidebar,
    default_excludes=no_excludes,
)
