"""MediaWiki sites, e.g., Wikipedia and game wikis such as eu4.paradoxwikis.com."""
import json
import re
from urllib.parse import quote

from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile
from sitepdf.sidebar import NavNode

GROUP_OVER = 300  # more articles than this are grouped under first-letter bookmarks

# A wiki has no sidebar that lists every page. The API does: ask it from inside
# the page, so a bot check the browser passed covers the requests too, and put
# the list into the page to be parsed. Articles only (namespace 0), no
# redirects, 500 at a time, at most 100 requests. Following Wikimedia's API
# etiquette, requests go one at a time a second apart (five seconds after a
# slow answer), with maxlag=5, and a maxlag error, 429 or 503 waits as long as
# Retry-After says before asking again, at most five times. The API's address comes from
# the page's EditURI link and the article address pattern from the API itself,
# because the wiki's own scripts (mw.config) may not have run yet.
EXPAND_JS = """
async () => {
  const get = k => (window.mw && mw.config) ? mw.config.get(k) : null;
  const edit = document.querySelector('link[rel="EditURI"]');
  const api = edit ? new URL(edit.getAttribute('href'), location.href).href.split('?')[0]
                   : location.origin + (get('wgScriptPath') || '') + '/api.php';
  const titles = [];
  const pause = ms => new Promise(done => setTimeout(done, ms));
  // seconds the server asks us to wait, 5 when it does not say, at most 60
  const told = response => Math.min(60, Number(response.headers.get('Retry-After')) || 5);
  let main = null, articlePath = null, cont = null, gap = 0, waits = 0;
  for (let n = 0; n < 100; n++) {
    let url = api + '?action=query&list=allpages&apnamespace=0'
      + '&apfilterredir=nonredirects&aplimit=max&format=json&formatversion=2&maxlag=5';
    if (n === 0) url += '&meta=siteinfo&siprop=general';
    if (cont) url += '&apcontinue=' + encodeURIComponent(cont);
    try {
      await pause(gap);
      const started = Date.now();
      const response = await fetch(url);
      // one request at a time, a second apart; five seconds after a slow answer
      gap = Date.now() - started > 1000 ? 5000 : 1000;
      if (response.status === 429 || response.status === 503) {
        if (++waits > 5) break;
        gap = told(response) * 1000;
        n--;
        continue;
      }
      if (!response.ok) break;
      const data = await response.json();
      if (data.error && data.error.code === 'maxlag') {
        // the servers are busy; wait as told, then ask again
        if (++waits > 5) break;
        gap = told(response) * 1000;
        n--;
        continue;
      }
      const general = data.query && data.query.general;
      if (general) { main = general.mainpage; articlePath = general.articlepath; }
      ((data.query && data.query.allpages) || []).forEach(p => titles.push(p.title));
      cont = data.continue && data.continue.apcontinue;
      if (!cont) break;
    } catch (e) { break; }
  }
  if (!titles.length) return 0;
  const script = document.createElement('script');
  script.type = 'text/plain';
  script.id = 'sitepdf-mediawiki';
  script.textContent = JSON.stringify({
    server: location.origin,
    articlePath: articlePath || get('wgArticlePath') || '/wiki/$1',
    mainPage: main, titles});
  document.body.appendChild(script);
  return titles.length;
}
"""

# the Vector skins (old and 2022) and MonoBook; the article itself stays
HIDE_CSS = """
#mw-navigation, #mw-head, #mw-panel, #mw-page-base, #mw-head-base, #mw-header-container,
#siteNotice, #centralNotice, #footer, .mw-footer, .mw-footer-container, .mw-editsection,
.mw-jump-link, #p-personal, #column-one, .vector-header-container,
.vector-main-menu-container, .vector-page-toolbar, .vector-column-start,
.vector-column-end, .vector-sticky-header, .vector-page-titlebar-toc, #catlinks
{ display: none !important; }
#content, .mw-body { margin: 0 !important; border: 0 !important; max-width: none !important; }
/* some skins hang a banner on the title's ::before; print styles can drop it
   into the flow as an empty block above the title */
.firstHeading::before, .firstHeading::after { display: none !important; }
/* print only the article: whatever a wiki host adds around it, e.g. a network
   footer or ad bar, is neither the article, inside it, nor one of its parents */
body *:not(#content):not(#content *):not(:has(#content)) { display: none !important; }
"""

# the namespaces every wiki has, besides articles; "*_talk" covers the rest
NAMESPACES = ("Special|Talk|User|User_talk|File|File_talk|Image|Image_talk|Media|"
              "MediaWiki|MediaWiki_talk|Template|Template_talk|Help|Help_talk|"
              "Category|Category_talk|Module|Module_talk|Project|Project_talk|"
              "Portal|Draft|Gadget|Gadget_definition|Widget|Property|Form|[^/:?]*_talk")


def article_url(server: str, article_path: str, title: str) -> str:
    """The address MediaWiki gives an article: spaces as _, and its own percent-encoding."""
    name = quote(title.replace(" ", "_"), safe=";@$!*(),/~:")
    return server + article_path.replace("$1", name)


def parse_sidebar(html: str, base_url: str) -> list[NavNode]:
    soup = BeautifulSoup(html, "lxml")
    script = soup.find("script", id="sitepdf-mediawiki")
    if script is None:
        return []
    data = json.loads(script.get_text())
    server, path = data["server"], data["articlePath"]
    main = data.get("mainPage")
    nodes = [NavNode(title=main, url=article_url(server, path, main))] if main else []
    pages = [NavNode(title=t, url=article_url(server, path, t))
             for t in data["titles"] if t != main]
    if len(pages) <= GROUP_OVER:
        return nodes + pages
    groups: dict[str, NavNode] = {}
    for page in pages:
        first = page.title[:1].upper()
        letter = first if first.isalpha() else "#"
        groups.setdefault(letter, NavNode(title=letter, url=None)).children.append(page)
    return nodes + [groups[k] for k in sorted(groups, key=lambda k: (k != "#", k))]


def default_excludes(start_url: str, html: str, scope_prefix: str) -> list[str]:
    # every article links to its edit, history, old revision and diff pages,
    # and to talk, user and special pages; a crawl would wander into thousands
    excludes = [r"(?i)/(index|api|load|rest)\.php",
                r"[?&](action|oldid|diff|curid|printable|redirect|veaction|"
                r"mobileaction|useskin|uselang|section)=",
                rf"(?i)/({NAMESPACES})(:|%3A)"]
    name = _site_name(html)
    if name:  # the wiki's own project namespace, e.g. Europa_Universalis_4_Wiki:About
        excludes.append(rf"(?i)/{re.escape(name.replace(' ', '_'))}(:|%3A)")
    return excludes


def _site_name(html: str) -> str | None:
    """wgSiteName, else the OpenSearch link's title, e.g. "Europa Universalis 4 Wiki (en)"."""
    site = re.search(r'"wgSiteName":\s*"([^"]+)"', html)
    if site:
        return site.group(1)
    link = BeautifulSoup(html, "lxml").find(
        "link", attrs={"type": "application/opensearchdescription+xml"})
    title = (link.get("title") or "").strip() if link else ""
    return re.sub(r"\s*\([^)]*\)$", "", title) or None


MEDIAWIKI = Profile(
    name="mediawiki",
    generator_prefix="mediawiki",
    content_selector="#content",
    hide_css=HIDE_CSS,
    static_content=True,
    expand_js=EXPAND_JS,
    parse_sidebar=parse_sidebar,
    default_excludes=default_excludes,
)
