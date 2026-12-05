"""Find a site's pages: sitemaps, robots.txt, and links in HTML."""
from dataclasses import dataclass
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup

from sitepdf.urls import try_raw

USER_AGENT = "Mozilla/5.0 (compatible; site-pdf/0.2)"
SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


@dataclass
class Fetched:
    url: str
    status: int
    content_type: str
    text: str
    error: str = ""


def http_get(url: str, timeout: float = 30) -> Fetched:
    try:
        resp = requests.get(url, timeout=timeout,
                            headers={"User-Agent": USER_AGENT})
    except requests.RequestException as exc:
        return Fetched(url=url, status=0, content_type="", text="", error=str(exc))
    return Fetched(url=resp.url, status=resp.status_code,
                   content_type=resp.headers.get("Content-Type", ""),
                   text=resp.text)


def parse_sitemap(xml_text: str) -> tuple[list[str], list[str]]:
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return [], []
    pages = [el.text.strip() for el in root.findall("sm:url/sm:loc", SITEMAP_NS)
             if el.text]
    children = [el.text.strip()
                for el in root.findall("sm:sitemap/sm:loc", SITEMAP_NS) if el.text]
    return pages, children


def robots_sitemaps(robots_text: str) -> list[str]:
    found = []
    for line in robots_text.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip().lower() == "sitemap" and value.strip():
            found.append(value.strip())
    return found


def _fetch_sitemap(url: str, get) -> tuple[list[str], list[str]]:
    resp = get(url)
    if resp.status != 200:
        return [], []
    return parse_sitemap(resp.text)


def sitemap_page_urls(start_url: str, get=http_get, scope_prefix: str = "/") -> list[str]:
    parts = urlsplit(start_url)
    root = f"{parts.scheme}://{parts.netloc}"
    robots = get(root + "/robots.txt")
    locations = robots_sitemaps(robots.text) if robots.status == 200 else []
    if not locations:
        locations = [root + "/sitemap.xml"]
    # a docs folder often has its own sitemap, e.g. when the site root's is
    # blocked or lists only the marketing pages
    folder = root + scope_prefix + "sitemap.xml"
    if scope_prefix != "/" and folder not in locations:
        locations.append(folder)
    pages: list[str] = []
    for location in locations:
        found, children = _fetch_sitemap(location, get)
        pages.extend(found)
        for child in children:  # follow a sitemap index one level only
            pages.extend(_fetch_sitemap(child, get)[0])
    return list(dict.fromkeys(pages))


def canonical_link(html: str, base_url: str) -> str | None:
    """The page's <link rel="canonical"> address, resolved against base_url."""
    soup = BeautifulSoup(html, "lxml")
    for link in soup.find_all("link", href=True):
        rel = link.get("rel") or []
        if isinstance(rel, str):
            rel = rel.split()
        if any(r.lower() == "canonical" for r in rel) and link["href"].strip():
            return try_raw(link["href"].strip(), base=base_url)
    return None


def extract_links(html: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.lower().startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        link = try_raw(href, base=base_url)
        if link is not None:
            links.append(link)
    return list(dict.fromkeys(links))
