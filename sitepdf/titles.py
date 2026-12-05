"""Pick a bookmark title from a page's HTML."""
from bs4 import BeautifulSoup

SEPARATORS = (" | ", " – ", " — ", " - ")


def strip_site_name(title: str) -> str:
    for sep in SEPARATORS:
        if sep in title:
            return title.rsplit(sep, 1)[0].strip()
    return title.strip()


def _text(tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()) if tag else ""


def page_title(html: str, content_selector: str = "body") -> str | None:
    soup = BeautifulSoup(html, "lxml")
    content = soup.select_one(content_selector)
    for h1 in ((content.find("h1") if content else None), soup.find("h1")):
        if _text(h1):
            return _text(h1)
    og = soup.find("meta", attrs={"property": "og:title"})
    if og and (og.get("content") or "").strip():
        return strip_site_name(og["content"])
    if _text(soup.title):
        return strip_site_name(_text(soup.title))
    return None
