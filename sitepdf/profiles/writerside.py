"""JetBrains Writerside help sites, e.g., jetbrains.com/help/pycharm."""
import json
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile
from sitepdf.sidebar import NavNode

# The sidebar is drawn by script from HelpTOC.json, which holds the whole
# outline. Put the file into the page so it is recorded and can be parsed.
EXPAND_JS = """
async () => {
  const response = await fetch('HelpTOC.json');
  if (!response.ok) return 0;
  const script = document.createElement('script');
  script.type = 'application/json';
  script.id = 'sitepdf-toc';
  script.textContent = await response.text();
  document.body.appendChild(script);
  return 1;
}
"""

# The site's print styles add a 3 cm top margin and a "page N of M" counter for
# each topic, which is wrong in one merged PDF.
HIDE_CSS = """
header, footer, aside, .app__sidebar, .app__header, .app__footer, .toc,
.feedback-side-panel, .site-header, .site-footer, #jetbrains-cookies-banner,
.jetbrains-cookies-banner { display: none !important; }
article { max-width: 100% !important; margin-left: 0 !important; }
@page { margin-top: 0.5in !important; @bottom-center { content: none !important; } }
"""


def _node(page_id: str, pages: dict, base_url: str) -> NavNode | None:
    page = pages.get(page_id)
    if page is None or not page.get("title"):
        return None
    url = urljoin(base_url, page["url"]) if page.get("url") else None
    children = [n for n in (_node(c, pages, base_url) for c in page.get("pages", []))
                if n is not None]
    return NavNode(title=page["title"], url=url, children=children)


def parse_sidebar(html: str, base_url: str) -> list[NavNode]:
    soup = BeautifulSoup(html, "lxml")
    script = soup.find("script", id="sitepdf-toc")
    if script is None:
        return []
    try:
        data = json.loads(script.get_text())
        pages = data["entities"]["pages"]
        top = data["topLevelIds"]
    except (ValueError, KeyError, TypeError):
        return []
    return [n for n in (_node(i, pages, base_url) for i in top) if n is not None]


def default_excludes(start_url: str, html: str, scope_prefix: str) -> list[str]:
    # help for older releases lives in folders such as 2024.1/
    return [rf"^https?://[^/]+{re.escape(scope_prefix)}\d{{4}}\.\d+(/|$)"]


WRITERSIDE = Profile(
    name="writerside",
    generator_prefix=None,
    content_selector="article",
    hide_css=HIDE_CSS,
    static_content=True,
    expand_js=EXPAND_JS,
    parse_sidebar=parse_sidebar,
    default_excludes=default_excludes,
    markers=("resources.jetbrains.com/writerside/",),
)
