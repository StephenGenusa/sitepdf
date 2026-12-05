"""Mintlify sites, e.g., anaconda.com/docs."""
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile, no_excludes
from sitepdf.sidebar import NavNode
from sitepdf.urls import bare_host

# The sidebar shows only the current tab and is drawn by script. llms.txt lists
# every page in navigation order, so put it into the page to be parsed. It sits
# in the docs root folder: try the page's folder, then each parent.
EXPAND_JS = """
async () => {
  const parts = location.pathname.split('/').filter(Boolean);
  for (let n = parts.length - 1; n >= 0; n--) {
    const folder = '/' + parts.slice(0, n).join('/') + (n ? '/' : '');
    const url = location.origin + folder + 'llms.txt';
    try {
      const response = await fetch(url);
      if (!response.ok) continue;
      const text = await response.text();
      if (!text.includes('](')) continue;
      const script = document.createElement('script');
      script.type = 'text/plain';
      script.id = 'sitepdf-llms';
      script.dataset.base = url;
      script.textContent = text;
      document.body.appendChild(script);
      return 1;
    } catch (e) {}
  }
  return 0;
}
"""

HIDE_CSS = """
#navbar, #sidebar, #footer, #table-of-contents, #banner, #pagination,
.feedback-toolbar, #page-context-menu, [data-assistant-bar],
[data-assistant-sheet-container], [role=dialog][aria-label="Navigation tip"]
{ display: none !important; }
#content-area { max-width: 100% !important; margin: 0 !important; padding-top: 0 !important; }
"""

ENTRY = re.compile(r"^\s*-\s*\[([^\]]+)\]\(([^)\s]+)\)")


def _title(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


def parse_sidebar(html: str, base_url: str) -> list[NavNode]:
    soup = BeautifulSoup(html, "lxml")
    script = soup.find("script", id="sitepdf-llms")
    if script is None:
        return []
    llms = urlsplit(script.get("data-base", ""))
    root = llms.path.rsplit("/", 1)[0] + "/"  # the docs root folder
    host = bare_host(llms.netloc)
    nodes: list[NavNode] = []
    groups: dict[str, NavNode] = {}
    for line in script.get_text().splitlines():
        match = ENTRY.match(line)
        if match is None:
            continue
        title, url = match.group(1).strip(), match.group(2)
        if not url.endswith(".md"):
            continue  # specs and other files, not pages
        url = url.removesuffix(".md")
        parts = urlsplit(url)
        if bare_host(parts.netloc) != host or not parts.path.startswith(root):
            continue
        rel = parts.path[len(root):]
        page = NavNode(title=title, url=url)
        if "/" not in rel:
            nodes.append(page)
            continue
        section = rel.split("/", 1)[0]
        if section not in groups:
            groups[section] = NavNode(title=_title(section), url=None)
            nodes.append(groups[section])
        groups[section].children.append(page)
    return nodes


MINTLIFY = Profile(
    name="mintlify",
    generator_prefix="mintlify",
    content_selector="#content",
    hide_css=HIDE_CSS,
    static_content=True,
    expand_js=EXPAND_JS,
    parse_sidebar=parse_sidebar,
    default_excludes=no_excludes,
)
