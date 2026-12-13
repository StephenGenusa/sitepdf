"""Build a URL list from the links on a few pages, e.g. a wiki outline and glossary.

A recipe names the source pages and how to take links from each:

    output = "wikipedia-cs.txt"

    [[source]]
    page = "https://en.wikipedia.org/wiki/Outline_of_computer_science"
    take = "body"        # links in the article text
    group = "sections"   # each section or subsection heading becomes a bookmark group

    [[source]]
    page = "https://en.wikipedia.org/wiki/Glossary_of_computer_science"
    take = "terms"       # only the defined terms
    group = "Glossary"   # one bookmark group with this name

An optional [pool] adds pages that several overview pages link to:

    [pool]
    group = "More topics"
    min_pages = 3            # linked from at least this many of the pages
    pages = ["https://en.wikipedia.org/wiki/Computer_science",
             { page = "https://en.wikipedia.org/wiki/Template:Computer_science", take = "all" }]

take is "terms" (the first link of each <dt>), "items" (the first link of each
list entry, <li>, e.g. each person in a list of people), "body" (the article
text) or "all" (everything but reference lists). All but "all" leave out
references, navigation boxes, notes at the top, and the See also, References,
Further reading and External links sections. Each source page is listed first
unless include_page = false.

A source can stand for a run of numbered pages, e.g. the pages of a blog
index, and can keep only the links whose address fits a pattern:

    [[source]]
    page = "https://example.com/blog?p={n}"
    pages = [0, 206]                 # {n} is each number from first to last
    take = "all"
    group = "Blog"
    include_page = false
    match = "/blog/[^/?]+/[^/?]+$"   # a regular expression, searched in the address

The list is written with ## group lines, ready to
edit and then capture with: python site_pdf.py <output>.
"""
import re
import tomllib
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from sitepdf.profiles import detect_profile
from sitepdf.render import pause_between
from sitepdf.urls import Scope, bare_host, try_normalize

TAKES = ("terms", "items", "body", "all")

REFERENCES = (".reflist, .references, ol.references, .refbegin, .mw-references-wrap, "
              "sup.reference, .mw-cite-backlink")
NOT_ARTICLE_TEXT = (".navbox, .navbox-styles, .vertical-navbox, [role=navigation], .sidebar, "
                    ".hatnote, .portalbox, .portal, .metadata, .ambox, .noprint, #toc, .toc, "
                    ".mw-editsection, #catlinks, .catlinks, .printfooter, .mw-jump-link")
END_SECTIONS = {"see also", "references", "notes", "further reading", "external links",
                "bibliography", "sources", "citations", "footnotes", "notes and references"}


@dataclass
class Source:
    page: str
    take: str = "body"
    group: str = "sections"
    include_page: bool = True
    match: str = ""   # keep only links whose address this pattern is found in


@dataclass
class Pool:
    """Pages whose links count as votes: a link on at least min_pages of them is added."""
    group: str
    min_pages: int
    pages: list[Source]


@dataclass
class Recipe:
    output: Path
    sources: list[Source]
    pool: Pool | None = None
    notes: list[str] = field(default_factory=list)  # one line per [[source]], for the list's header


def load_recipe(path: Path) -> Recipe:
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path} is not valid TOML: {exc}") from None
    sources, notes = [], []
    for number, item in enumerate(data.get("source", []), 1):
        where = f"source {number} in {path}"
        if not item.get("page"):
            raise ValueError(f"{where} needs a page")
        take = item.get("take", "body")
        if take not in TAKES:
            raise ValueError(f"{where}: take must be one of "
                             f"{', '.join(TAKES)}, not {take!r}")
        match = item.get("match", "")
        try:
            re.compile(match)
        except (re.error, TypeError) as exc:
            raise ValueError(f"{where}: match is not a regular expression: {exc}") from None
        group = item.get("group", "sections")
        pages, note = _numbered_pages(where, item["page"], item.get("pages"))
        notes.append(f"{note} (take {take}, group {group}"
                     + (f", match {match}" if match else "") + ")")
        sources += [Source(page=page, take=take, group=group,
                           include_page=bool(item.get("include_page", True)), match=match)
                    for page in pages]
    if not sources:
        raise ValueError(f"{path} has no [[source]]")
    output = Path(data.get("output", f"{path.stem}.txt"))
    if output.suffix.lower() != ".txt":
        raise ValueError(f"{path}: output must be a .txt list, not {output}")
    return Recipe(output=output, sources=sources, pool=_load_pool(path, data.get("pool")),
                  notes=notes)


def _numbered_pages(where: str, page: str, span) -> tuple[list[str], str]:
    """The pages a source stands for, and a line that describes them.

    pages = [first, last] puts each number in place of {n} in the address.
    """
    if span is None:
        if "{n}" in page:
            raise ValueError(f"{where}: the page has {{n}}, so it needs pages = [first, last]")
        return [page], page
    if "{n}" not in page:
        raise ValueError(f"{where}: pages needs {{n}} in the page address")
    if (not isinstance(span, list) or len(span) != 2
            or not all(type(n) is int for n in span) or span[0] > span[1]):
        raise ValueError(f"{where}: pages must be [first and last] numbers, first no "
                         "larger than last, e.g. [0, 206]")
    first, last = span
    return ([page.replace("{n}", str(n)) for n in range(first, last + 1)],
            f"{page} for n from {first} to {last}")


def _load_pool(path: Path, raw: dict | None) -> Pool | None:
    if raw is None:
        return None
    group = raw.get("group", "More topics")
    take = raw.get("take", "body")
    min_pages = raw.get("min_pages", 2)
    if not raw.get("pages"):
        raise ValueError(f"[pool] in {path} needs pages")
    if not isinstance(min_pages, int) or min_pages < 1:
        raise ValueError(f"[pool] in {path}: min_pages must be a whole number of 1 or more")
    pages = []
    for item in raw["pages"]:
        item = {"page": item} if isinstance(item, str) else item
        if not item.get("page"):
            raise ValueError(f"a [pool] page in {path} needs a page")
        if item.get("take", take) not in TAKES:
            raise ValueError(f"[pool] in {path}: take must be one of {', '.join(TAKES)}")
        pages.append(Source(page=item["page"], take=item.get("take", take), group=group,
                            include_page=False))
    return Pool(group=group, min_pages=min_pages, pages=pages)


@dataclass
class Report:
    output: Path
    counts: list[tuple[str, int]] = field(default_factory=list)  # (source page, entries)
    pool: int = 0      # pages the pool added that the sources had not listed
    written: int = 0
    added: int = 0     # new pages a --new run put on the list


def _heading_text(heading) -> str:
    return " ".join(heading.get_text(" ", strip=True).split())


def _drop_end_sections(root) -> None:
    """Remove See also, References and similar sections, up to the next h2."""
    for h2 in root.find_all("h2"):
        if _heading_text(h2).lower() not in END_SECTIONS:
            continue
        # MediaWiki wraps headings in <div class="mw-heading"> in newer versions
        block = h2.parent if "mw-heading" in (h2.parent.get("class") or []) else h2
        for sibling in list(block.find_next_siblings()):
            if sibling.name == "h2" or sibling.find("h2"):
                break
            sibling.decompose()
        block.decompose()


def title_of(html: str, page_url: str) -> str:
    """The page's heading, else its <title>, else its address."""
    soup = BeautifulSoup(html, "lxml")
    tag = soup.select_one("#firstHeading") or soup.find("h1") or soup.title
    return (_heading_text(tag) if tag else "") or page_url


def pick_links(html: str, page_url: str, *, take: str, group: str,
               match: str = "") -> list[tuple[str, str]]:
    """(group, url) for each page linked from html, in page order, each once.

    match, when given, keeps only the links whose address the pattern is found in.

    group "sections" names each link by the nearest h2 or h3 heading above
    it, or the page title before the first heading; any other value names
    them all.
    """
    soup = BeautifulSoup(html, "lxml")
    profile = detect_profile(html)
    root = soup.select_one(profile.content_selector) if profile.content_selector != "body" else None
    root = root or soup.body or soup
    page_title = title_of(html, page_url)
    for tag in root.select(REFERENCES):
        tag.decompose()
    if take != "all":
        for tag in root.select(NOT_ARTICLE_TEXT):
            tag.decompose()
        _drop_end_sections(root)

    host = bare_host(urlsplit(page_url).netloc)
    scope = Scope(host, "/", excludes=tuple(profile.default_excludes(page_url, html, "/")))
    self_url = try_normalize(page_url)
    wanted = re.compile(match) if match else None

    def accept(a) -> str | None:
        href = (a.get("href") or "").strip()
        if not href or href.startswith("#") or "new" in (a.get("class") or []):
            return None  # same page, or a red link to a page that does not exist
        url = try_normalize(urljoin(page_url, href))
        if url is None or url == self_url:
            return None
        if wanted is None:
            return url if scope.allows(url) else None
        # an address the recipe's pattern names is a page, whatever it ends in
        named = replace(scope, pages=frozenset((url,)))
        return url if wanted.search(url) and named.allows(url) else None

    if take in ("terms", "items"):
        anchors = [tag.find("a", href=True)
                   for tag in root.find_all("dt" if take == "terms" else "li")]
        candidates = [(group, a) for a in anchors if a is not None]
    else:
        current = page_title
        candidates = []
        for el in root.find_all(["h2", "h3", "a"]):
            if el.name in ("h2", "h3"):
                # the nearest heading names the group: a subheading's links get
                # their own group, links straight under a heading get its group
                current = _heading_text(el)
            elif el.get("href"):
                candidates.append((current if group == "sections" else group, el))
    picked, seen = [], set()
    for name, a in candidates:
        url = accept(a)
        if url is not None and url not in seen:
            seen.add(url)
            picked.append((name, url))
    return picked


def write_list(path: Path, picked: list[tuple[str, str]], header: list[str]) -> int:
    """Write (group, url) pairs as a URL list; each URL once, under its first group.

    Groups with the same name are merged, in the order they first appear.
    Returns how many URLs were written.
    """
    groups: dict[str, list[str]] = {}
    seen: set[str] = set()
    for name, url in picked:
        if url in seen:
            continue
        seen.add(url)
        groups.setdefault(name, []).append(url)
    lines = [f"# {line}" for line in header]
    for name, urls in groups.items():
        lines += ["", f"## {name}", *urls]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(seen)


def fetch_pages(urls: list[str], delay: float = 3.0, jitter: float = 0.5,
                plain_headers: bool = False):
    """Yield (url, final url, html) for each page, loaded in a browser.

    plain_headers: see open_browser.

    A browser passes script bot checks; pages are loaded one at a time, with
    delay seconds between them, varied by up to +/- jitter of the delay.
    """
    from playwright.sync_api import sync_playwright

    from sitepdf.browser import open_browser, settle

    with sync_playwright() as p:
        browser, options = open_browser(p, plain_headers=plain_headers)
        context = browser.new_context(service_workers="block", color_scheme="light",
                                      **options)
        try:
            for number, url in enumerate(urls):
                if number:
                    pause_between(delay, jitter)
                page = context.new_page()
                try:
                    settle(page, url)
                    yield url, page.url, page.content()
                finally:
                    page.close()
        finally:
            browser.close()


def add_new(recipe: Recipe, fetch) -> Report:
    """Add the links the list does not have yet, each on top of its group.

    For a list whose sources show the newest pages first, e.g. a blog index:
    source pages are loaded in order until one has no new link, so the older
    index pages are not asked for. A recipe's pool is not read.
    """
    if not recipe.output.is_file():
        raise ValueError(f"{recipe.output} is no list yet; run make-list without --new first")
    lines = recipe.output.read_text(encoding="utf-8").splitlines()
    known = {line.strip() for line in lines if line.strip() and not line.startswith("#")}
    report = Report(output=recipe.output, written=len(known))
    new: dict[str, list[str]] = {}
    pages = fetch(list(dict.fromkeys(s.page for s in recipe.sources)))
    try:
        for source, (_, final_url, html) in zip(recipe.sources, pages):
            entries = pick_links(html, final_url, take=source.take, group=source.group,
                                 match=source.match)
            if source.include_page:
                name = title_of(html, final_url) if source.group == "sections" else source.group
                entries.insert(0, (name, try_normalize(final_url) or final_url))
            fresh = [(name, url) for name, url in entries if url not in known]
            report.counts.append((source.page, len(fresh)))
            if not fresh:
                break
            for name, url in fresh:
                known.add(url)
                new.setdefault(name, []).append(url)
    finally:
        if hasattr(pages, "close"):
            pages.close()  # closes the browser when the loop stopped early
    report.added = sum(len(urls) for urls in new.values())
    if not report.added:
        return report
    for name, urls in new.items():
        if f"## {name}" in lines:
            at = lines.index(f"## {name}") + 1
            lines[at:at] = urls
        else:
            lines += ["", f"## {name}", *urls]
    top = next((i for i, line in enumerate(lines) if not line.startswith("#")), len(lines))
    lines.insert(top, f"# {report.added} new pages added by make-list --new on {date.today()}")
    recipe.output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report.written = len(known)
    return report


def make_list(recipe_path: Path, fetch=None, new_only: bool = False) -> Report:
    """Read the recipe, take links from each source page, and write the list.

    new_only: keep the list and add only the links it lacks; see add_new.
    """
    recipe = load_recipe(recipe_path)
    fetch = fetch or fetch_pages
    if new_only:
        return add_new(recipe, fetch)
    report = Report(output=recipe.output)
    pool_pages = recipe.pool.pages if recipe.pool else []
    wanted = list(dict.fromkeys(s.page for s in recipe.sources + pool_pages))
    loaded = {url: (final_url, html) for url, final_url, html in fetch(wanted)}
    picked: list[tuple[str, str]] = []
    for source in recipe.sources:
        final_url, html = loaded[source.page]
        entries = pick_links(html, final_url, take=source.take, group=source.group,
                             match=source.match)
        if source.include_page:
            name = title_of(html, final_url) if source.group == "sections" else source.group
            entries.insert(0, (name, try_normalize(final_url) or final_url))
        report.counts.append((source.page, len(entries)))
        picked += entries
    if recipe.pool:
        listed = {url for _, url in picked}
        votes: dict[str, int] = {}
        for source in pool_pages:
            final_url, html = loaded[source.page]
            for _, url in pick_links(html, final_url, take=source.take, group=source.group):
                votes[url] = votes.get(url, 0) + 1  # pick_links lists each URL once per page
        added = [url for url, n in votes.items()
                 if n >= recipe.pool.min_pages and url not in listed]
        report.pool = len(added)
        picked += [(recipe.pool.group, url) for url in added]
    header = [f"made by make-list from {Path(recipe_path).name} on {date.today()}",
              *[f"source: {note}" for note in recipe.notes]]
    if recipe.pool:
        header.append(f"pool: pages linked from at least {recipe.pool.min_pages} of "
                      f"{len(pool_pages)} pages, under {recipe.pool.group}")
    header.append("edit freely; ## lines are bookmark groups")
    report.written = write_list(recipe.output, picked, header)
    return report
