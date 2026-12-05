"""Choose the articles on a topic from a wiki ZIM.

Three signals say an article belongs: the starting article links to it, it is
in one of the starting article's categories (or a subcategory a level or two
down), and the ZIM's full-text search finds it for the phrase. No signal is
trusted alone: an article needs two.
"""
import json
import re
import unicodedata
from collections import deque
from dataclasses import dataclass

from bs4 import BeautifulSoup

from sitepdf.zimread import (NAMESPACES, Addresses, Zim, is_article,  # noqa: F401
                             links_in, links_of)

MAX_CATEGORY_PAGES = 300
SEARCH_HITS = 1000
SEARCH_TOP = 300
LINK_POINTS = 3
CATEGORY_POINTS = {0: 3, 1: 2, 2: 1}
_WG_CATEGORIES = re.compile(r'"wgCategories"\s*:\s*(\[.*?\])', re.S)


class NoStart(Exception):
    """No article could be found to start the topic from."""


@dataclass
class Selection:
    start: str               # entry path
    paths: list[str]         # start first, then by rank; at most the limit
    links: int               # articles with the link signal
    in_categories: int       # articles with the category signal
    category_pages: int      # category pages read
    category_limit_hit: bool
    search_hits: int         # articles with the search signal
    qualifying: int          # articles with two or more signals, the start included
    exact: bool = True       # False when articles past the limit were counted unread


def is_disambiguation(html: str) -> bool:
    found = _WG_CATEGORIES.search(html)
    if not found:
        return False
    try:
        names = json.loads(found.group(1))
    except ValueError:
        return False
    return any("disambiguation pages" in str(name).lower() for name in names)


def _usable(zim: Zim, path: str | None, plain: bool) -> str | None:
    resolved = zim.resolve(path) if path else None
    if resolved is None or not is_article(resolved) or not zim.is_html(resolved):
        return None
    if plain and is_disambiguation(zim.text(resolved)):
        return None
    return resolved


def start_article(zim: Zim, phrase: str, start: str | None = None) -> str:
    """The article a topic starts from: the one named, else the best title match."""
    if start is not None:
        for name in (start, start.strip().replace(" ", "_")):
            found = _usable(zim, name, plain=False)
            if found:
                return found
        raise NoStart(start)
    words = phrase.strip().replace(" ", "_")
    # a disambiguation page is never picked for the user, even with the exact title
    found = _usable(zim, words[:1].upper() + words[1:], plain=True)
    if found:
        return found
    for name in zim.suggest(phrase):
        found = _usable(zim, name, plain=True)
        if found:
            return found
    # the same search the selection uses, so it is run once
    for name in zim.search(phrase, SEARCH_HITS)[:25]:
        found = _usable(zim, name, plain=True)
        if found:
            return found
    raise NoStart(phrase)


def category_members(zim: Zim, roots: list[str], depth: int,
                     max_pages: int = MAX_CATEGORY_PAGES) -> tuple[dict[str, int], int, bool]:
    """Articles in the root categories and their subcategories down to depth.

    Returns (article -> shallowest level, category pages read, whether the
    page limit stopped the walk). Breadth-first, in page order.
    """
    level_of = {root: 0 for root in roots}
    queue = deque(level_of)
    members: dict[str, int] = {}
    read = 0
    while queue:
        if read >= max_pages:
            return members, read, True
        name = queue.popleft()
        level = level_of[name]
        soup = BeautifulSoup(zim.text(name), "lxml")
        read += 1
        block = soup.select_one("#mw-pages")
        for path in links_in(zim, block) if block is not None else []:
            if is_article(path):
                members.setdefault(path, level)
        block = soup.select_one("#mw-subcategories")
        if level < depth and block is not None:
            for path in links_in(zim, block):
                if path.startswith("Category:") and path not in level_of:
                    level_of[path] = level + 1
                    queue.append(path)
    return members, read, False


def select(zim: Zim, phrase: str, *, start: str | None = None, limit: int = 500,
           category_depth: int = 1) -> Selection:
    first = start_article(zim, phrase, start)
    soup = BeautifulSoup(zim.text(first), "lxml")
    named = soup.select_one("#mw-normal-catlinks")
    roots = [p for p in (links_in(zim, named) if named is not None else [])
             if p.startswith("Category:")]
    for block in soup.select("#catlinks"):
        block.decompose()
    linked = {p for p in links_in(zim, soup) if is_article(p)} - {first}
    in_category, pages_read, limit_hit = category_members(zim, roots, category_depth)
    in_category.pop(first, None)
    rank: dict[str, int] = {}
    for position, hit in enumerate(zim.search(phrase, SEARCH_HITS)):
        path = zim.resolve(hit)
        if path and is_article(path) and path != first:
            rank.setdefault(path, position)

    def score(path: str) -> int:
        points = LINK_POINTS if path in linked else 0
        if path in in_category:
            points += CATEGORY_POINTS.get(in_category[path], 0)
        if path in rank:
            points += 2 if rank[path] < SEARCH_TOP else 1
        return points

    candidates = [p for p in linked | set(in_category) | set(rank)
                  if (p in linked) + (p in in_category) + (p in rank) >= 2
                  and zim.is_html(p)]
    title = {p: (zim.entry(p).title or p).casefold() for p in candidates}
    candidates.sort(key=lambda p: (-score(p), rank.get(p, SEARCH_HITS), title[p], p))
    kept, qualifying, exact = [first], 1, True
    for position, path in enumerate(candidates):
        if len(kept) >= limit:
            # the rest are counted as they stand: reading each one to drop the few
            # disambiguation pages among them would cost more than the count is worth
            qualifying += len(candidates) - position
            exact = False
            break
        if is_disambiguation(zim.text(path)):
            continue
        qualifying += 1
        kept.append(path)
    return Selection(first, kept, len(linked), len(in_category), pages_read, limit_hit,
                     len(rank), qualifying, exact)


def slug(phrase: str) -> str:
    """A file name for a phrase: lower case letters and digits of any script, the
    rest as single hyphens."""
    # accents come off Latin letters only: in other scripts the marks are the letter
    plain = "".join(base if base.isascii() else c
                    for c in phrase
                    for base in [unicodedata.normalize("NFKD", c)[:1] or c])
    return re.sub(r"[\W_]+", "-", plain.lower()).strip("-")


def list_text(zim: Zim, addresses: Addresses, selection: Selection, phrase: str) -> str:
    """The selection as a page list: one address and title per line, in print order."""
    lines = [f"# Topic: {phrase}",
             f"# From {zim.name}, dated {zim.date[:10]}",
             f"# {len(selection.paths)} of {'' if selection.exact else 'about '}"
             f"{selection.qualifying} articles that qualify",
             ""]
    for path in selection.paths:
        entry = zim.entry(path)
        title = " ".join(entry.title.split()) if entry and entry.title else ""
        lines.append(addresses.address(path) + (f"\t{title}" if title else ""))
    return "\n".join(lines) + "\n"
