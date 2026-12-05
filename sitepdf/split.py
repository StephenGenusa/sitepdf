"""Write one PDF per year or half year instead of a single very large one, e.g. for a blog.

Merging 38,000 pages into one PDF used more memory than the machine had, and
a 6 GB PDF of one year did not open in a viewer.
"""
import json
import re
from pathlib import Path

from bs4 import BeautifulSoup

from sitepdf.manifest import PageEntry

UNDATED = "undated"
DATE = re.compile(r"^(\d{4})-(\d{2})")
MODES = ("year", "half-year")


def _date(value) -> tuple[int, int] | None:
    found = DATE.match(value.strip()) if isinstance(value, str) else None
    if not found or not 1 <= int(found.group(2)) <= 12:
        return None
    return int(found.group(1)), int(found.group(2))


def _dates(data):
    """Every datePublished value in a JSON-LD block, outermost first."""
    if isinstance(data, dict):
        if "datePublished" in data:
            yield data["datePublished"]
        for value in data.values():
            yield from _dates(value)
    elif isinstance(data, list):
        for item in data:
            yield from _dates(item)


def published_year(html: str | bytes) -> str | None:
    date = published_date(html)
    return str(date[0]) if date else None


def period(html: str | bytes, mode: str) -> str | None:
    """The part a page belongs in: "2026", or "2026-01-to-2026-06" / "2026-07-to-2026-12"."""
    date = published_date(html)
    if date is None:
        return None
    year, month = date
    if mode == "half-year":
        return f"{year}-01-to-{year}-06" if month <= 6 else f"{year}-07-to-{year}-12"
    return str(year)


def published_date(html: str | bytes) -> tuple[int, int] | None:
    """(year, month) the page says it was published, from its JSON-LD or meta tags.

    Dates shown in the page text are not used: on a blog they are often the
    dates of comments.
    """
    soup = BeautifulSoup(html, "lxml")
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        for value in _dates(data):
            date = _date(value)
            if date:
                return date
    for name in ("article:published_time", "datePublished", "date"):
        tag = (soup.find("meta", attrs={"property": name})
               or soup.find("meta", attrs={"name": name})
               or soup.find("meta", attrs={"itemprop": name}))
        date = _date(tag.get("content")) if tag else None
        if date:
            return date
    return None


def split_entries(entries: list[PageEntry], label_of) -> dict[str, list[PageEntry]]:
    """Group printed pages by label_of(entry), in the order each label is first met.

    A heading (an entry with no page) goes into each part that has a page
    under it. A page whose label is None goes into the UNDATED part.
    """
    parts: dict[str, list[PageEntry]] = {}
    placed: dict[str, set[int]] = {}
    above: list[PageEntry] = []  # the headings the current page sits under
    for entry in entries:
        if entry.url is None:
            while above and above[-1].level >= entry.level:
                above.pop()
            above.append(entry)
            continue
        if entry.status != "rendered" or not entry.pdf_name:
            continue
        label = label_of(entry) or UNDATED
        part = parts.setdefault(label, [])
        done = placed.setdefault(label, set())
        for heading in above:
            if heading.level < entry.level and id(heading) not in done:
                done.add(id(heading))
                part.append(heading)
        part.append(entry)
    return parts


def part_path(output: Path, label: str) -> Path:
    return output.with_name(f"{output.stem}-{label}{output.suffix}")
