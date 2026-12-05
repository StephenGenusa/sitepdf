"""Ordered outline entries for the PDF bookmarks."""
from dataclasses import dataclass
from urllib.parse import urlsplit

from sitepdf.sidebar import NavNode, sidebar_urls
from sitepdf.urls import normalize_url

OTHER_PAGES = "Other pages"


@dataclass
class PageEntry:
    index: int
    title: str
    level: int
    url: str | None
    status: str = "pending"
    pdf_name: str | None = None
    in_sidebar: bool = False
    page_title: str | None = None
    prefix: str = ""   # e.g. "[new] " in a --since PDF
    suffix: str = ""   # e.g. " (deleted 2026-09-12)"


def entry_title(entry: PageEntry) -> str:
    if entry.url is None:
        return entry.title
    # a sidebar title wins; an empty one (e.g. a URL list line) uses the page title
    sidebar = entry.in_sidebar and entry.title
    base = entry.title if sidebar or not entry.page_title else entry.page_title
    return f"{entry.prefix}{base}{entry.suffix}"


def _slug_title(url: str) -> str:
    parts = urlsplit(url)
    slug = parts.path.rstrip("/").rsplit("/", 1)[-1]
    slug = slug.removesuffix(".html").removesuffix(".htm")
    if not slug:
        return parts.netloc
    return slug.replace("-", " ").replace("_", " ").title()


def _relative_segments(url: str, scope_prefix: str) -> list[str]:
    path = urlsplit(url).path
    if (path.rstrip("/") + "/").startswith(scope_prefix):
        path = path[len(scope_prefix):]
    return [s for s in path.split("/") if s]


def _walk_sidebar(nodes: list[NavNode], level: int, out: list, seen: set) -> None:
    for node in nodes:
        url = normalize_url(node.url) if node.url else None
        if url is not None:
            if url in seen:
                url = None
            else:
                seen.add(url)
        if url is None and not node.children:
            continue
        out.append((node.title, level, url, True))
        _walk_sidebar(node.children, level + 1, out, seen)


def build_entries(start_url: str, sidebar: list[NavNode], page_urls: list[str],
                  scope_prefix: str = "/") -> list[PageEntry]:
    seen: set[str] = set()
    rows: list[tuple[str, int, str | None, bool]] = []

    start = normalize_url(start_url)
    if start not in {normalize_url(u) for u in sidebar_urls(sidebar)}:
        seen.add(start)
        rows.append((_slug_title(start), 1, start, False))

    _walk_sidebar(sidebar, 1, rows, seen)

    others = []
    for raw in page_urls:
        url = normalize_url(raw)
        if url not in seen:
            seen.add(url)
            others.append(url)

    if others:
        rows.append((OTHER_PAGES, 1, None, False))
        current_section = None
        for url in sorted(others):
            segments = _relative_segments(url, scope_prefix)
            if len(segments) <= 1:
                rows.append((_slug_title(url), 2, url, False))
                current_section = None
                continue
            section = segments[0].replace("-", " ").replace("_", " ").title()
            if section != current_section:
                rows.append((section, 2, None, False))
                current_section = section
            rows.append((_slug_title(url), 3, url, False))

    return [PageEntry(index=i, title=t, level=lv, url=u, in_sidebar=s)
            for i, (t, lv, u, s) in enumerate(rows)]
