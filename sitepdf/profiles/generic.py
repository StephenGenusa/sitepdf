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


def _own_text(li, sub) -> str:
    """The item's words outside its nested list, e.g. a button that opens a section."""
    text = " ".join(t.strip() for t in li.find_all(string=True)
                    if t.strip() and (sub is None or sub not in t.parents))
    return text if len(text) <= MAX_TITLE else ""


def _label(ul, box) -> str:
    """The heading of one list in a nav that has several: the element the list
    names with aria-labelledby, else the text just before the list."""
    ref = ul.get("aria-labelledby")
    named = box.find(id=ref) if ref else None
    before = named if named is not None else ul.find_previous_sibling()
    if before is None or before.find(["a", "ul"]) is not None:
        return ""
    text = before.get_text(" ", strip=True)
    return text if len(text) <= MAX_TITLE else ""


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
        title = link.get_text(" ", strip=True) if link is not None else _own_text(li, sub)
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
    lists = [ul for ul in best.find_all("ul") if ul.find_parent("ul") is None]
    if lists:
        nodes = []
        for ul in lists:
            items = _items(ul, base_url, host)
            label = _label(ul, best) if len(lists) > 1 else ""
            if label and items:
                nodes.append(NavNode(title=label, url=None, children=items))
            else:
                nodes.extend(items)
        return nodes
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
