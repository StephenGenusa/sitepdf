"""A text file of page URLs to print in the order given, instead of crawling a site.

One URL per line. A line "## Name" starts a bookmark group for the pages under
it. Blank lines and other lines starting with # are skipped. A title may
follow the URL after a space or tab; without one, the page's own title is
used. All URLs must be on one site, because the sync gives every page the
start page's host.
"""
from pathlib import Path
from urllib.parse import urlsplit

from sitepdf.sidebar import NavNode
from sitepdf.urls import bare_host, try_normalize


def list_outline(path: Path) -> list[NavNode]:
    """The list as outline nodes, ## lines as groups; raise ValueError for a bad list."""
    nodes: list[NavNode] = []
    group: NavNode | None = None
    seen: set[str] = set()
    hosts: set[str] = set()
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if line.startswith("## "):
            group = NavNode(title=line[3:].strip(), url=None)
            nodes.append(group)
            continue
        if not line or line.startswith("#"):
            continue
        raw, *rest = line.split(None, 1)  # URLs hold no spaces, so a title follows the first
        url = try_normalize(raw)
        if url is None or urlsplit(url).scheme not in ("http", "https"):
            raise ValueError(f"{path}, line {number}: {raw!r} is not a web address")
        hosts.add(bare_host(urlsplit(url).netloc))
        if url in seen:
            continue
        seen.add(url)
        page = NavNode(title=rest[0].strip() if rest else "", url=url)
        (group.children if group is not None else nodes).append(page)
    if not seen:
        raise ValueError(f"{path} has no URLs")
    if len(hosts) > 1:
        raise ValueError(f"{path} lists pages on {len(hosts)} hosts ({', '.join(sorted(hosts))}); "
                         "a list must stay on one site. Use one list per site.")
    return [n for n in nodes if n.url is not None or n.children]


def read_url_list(path: Path) -> list[tuple[str, str]]:
    """Return (url, title) pairs in file order; raise ValueError for a bad list."""
    pairs = []
    for node in list_outline(path):
        for page in node.children if node.url is None else [node]:
            pairs.append((page.url, page.title))
    return pairs
