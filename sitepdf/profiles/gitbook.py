"""GitBook sites, e.g., unsloth.ai/docs."""
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile
from sitepdf.sidebar import NavNode
from sitepdf.urls import try_raw

# GitBook pins its header and side panels in place, so they would cover the
# text on every printed page. The page title sits in a <header> inside <main>,
# so only the parts outside <main> are hidden.
HIDE_CSS = """
[data-gb-announcement-banner], header:not(main header), aside:not(main aside),
footer:not(main footer) { display: none !important; }
main { max-width: 100% !important; }
"""


def _parse_items(ul, base_url: str) -> list[NavNode]:
    nodes = []
    for li in ul.find_all("li", recursive=False):
        sub = li.find("ul")  # the item's own child list, if any
        own = [a for a in li.find_all("a") if sub is None or sub not in a.parents]
        link = own[0] if own else None
        if link is not None:
            title = link.get_text(" ", strip=True)
        else:
            # a group heading: its text is outside the child list
            texts = [t.strip() for t in li.find_all(string=True)
                     if t.strip() and (sub is None or sub not in t.parents)]
            title = " ".join(texts)  # e.g. an emoji and the words are separate
        href = link.get("href", "") if link is not None else ""
        url = try_raw(href, base=base_url) if href and not href.startswith("#") else None
        children = _parse_items(sub, base_url) if sub is not None else []
        if title:
            nodes.append(NavNode(title=title, url=url, children=children))
    return nodes


def parse_sidebar(html: str, base_url: str) -> list[NavNode]:
    soup = BeautifulSoup(html, "lxml")
    toc = soup.select_one('aside[data-testid="table-of-contents"]')
    root = toc.find("ul") if toc is not None else None
    return [] if root is None else _parse_items(root, base_url)


def _segments(path: str) -> list[str]:
    return [s for s in path.split("/") if s]


def default_excludes(start_url: str, html: str, scope_prefix: str) -> list[str]:
    """Skip GitBook's own endpoints, and translations.

    /~gitbook/ holds services, not pages: e.g. /docs/~gitbook/mcp answers a
    browser's GET with 405, so visiting it fails on every sync. Only page
    visits are excluded; a page's pictures still load from /~gitbook/image.
    A translation, /docs/fr/x, is /docs/x with one language folder added.
    """
    current = _segments(urlsplit(start_url).path)
    soup = BeautifulSoup(html, "lxml")
    excludes = [r"/~gitbook(/|$)"]
    for link in soup.find_all("link", rel="alternate", hreflang=True):
        if link["hreflang"] == "x-default":
            continue
        alt = _segments(urlsplit(link.get("href", "")).path)
        if len(alt) != len(current) + 1:
            continue
        for i in range(len(alt)):
            if alt[:i] + alt[i + 1:] == current:
                folder = "/" + "/".join(alt[: i + 1])
                excludes.append(rf"^https?://[^/]+{re.escape(folder)}(/|$)")
                break
    return list(dict.fromkeys(excludes))


GITBOOK = Profile(
    name="gitbook",
    generator_prefix="gitbook",
    content_selector="main",
    hide_css=HIDE_CSS,
    static_content=True,
    expand_js=None,  # the sidebar HTML already holds every link it shows
    parse_sidebar=parse_sidebar,
    default_excludes=default_excludes,
)
