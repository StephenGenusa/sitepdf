"""Read a ZIM file: its entries, its search index, and the web addresses of its entries.

A ZIM holds content by path, with no addresses, status codes or headers. This
module is the only one that imports libzim; the rest of the tool sees entry
paths, text and bytes.
"""
import functools
import hashlib
import inspect
import re
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator
from urllib.parse import quote, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup
from libzim.reader import Archive as _Archive
from libzim.search import Query, Searcher
from libzim.suggestion import SuggestionSearcher

from sitepdf import zimcrawl
from sitepdf.warcread import ListedPage, Record, archive_date

SAFE = "/:@!$&'()*+,;=-._~"
MAX_TEXT = 64 * 1024 * 1024  # no page is read into memory to be parsed beyond this
CRAWL_MARK = "_zim_static/wombatSetup.js"  # what zimit's current layout always has
NAMESPACES = ("Category:", "Portal:", "Template:", "Wikipedia:", "Help:",
              "File:", "User:", "Draft:", "Module:")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_CSS_URL = re.compile(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)"']*))\s*\)""", re.I)
_CSS_IMPORT = re.compile(r"""@import\s+(?:"([^"]*)"|'([^']*)')""", re.I)
_SRC_TAGS = ("img", "script", "source", "audio", "video", "iframe", "embed", "input")
_LINK_RELS = {"stylesheet", "icon", "preload"}


BadZim = zimcrawl.BadZim  # defined where importing it does not load libzim
HTML_TYPES = ("text/html", "application/xhtml+xml")


def _guarded(method):
    """A Zim method whose libzim errors come out as BadZim, with the file's name."""
    if inspect.isgeneratorfunction(method):
        @functools.wraps(method)
        def run(self, *args, **kwargs):
            try:
                yield from method(self, *args, **kwargs)
            except BadZim:
                raise
            except Exception as exc:  # libzim raises RuntimeError and others
                raise BadZim(f"{self.name} could not be read: {exc}") from None
    else:
        @functools.wraps(method)
        def run(self, *args, **kwargs):
            try:
                return method(self, *args, **kwargs)
            except BadZim:
                raise
            except Exception as exc:
                raise BadZim(f"{self.name} could not be read: {exc}") from None
    return run


@dataclass(frozen=True)
class Entry:
    path: str  # after redirects
    title: str
    mimetype: str
    size: int


@dataclass(frozen=True)
class Addresses:
    """The web addresses of a ZIM's entries: base plus the entry's path."""
    base: str  # ends with "/"

    def address(self, path: str) -> str:
        return self.base + quote(path, safe=SAFE)

    def path(self, url: str) -> str | None:
        """The entry path an address stands for, or None when it is not under the base."""
        try:
            there, here = urlsplit(url), urlsplit(self.base)
        except ValueError:
            return None
        if (there.scheme, there.netloc.lower()) != (here.scheme, here.netloc.lower()):
            return None
        if not there.path.startswith(here.path) or there.query:
            return None
        return unquote(there.path[len(here.path):]) or None


def canonical_base(html: str, path: str) -> str | None:
    """The page's canonical address with its own path taken off the end."""
    link = BeautifulSoup(html, "lxml").select_one('link[rel~="canonical"][href]')
    if link is None:
        return None
    href = link["href"].strip()
    for tail in (quote(path, safe=SAFE), path):
        if tail and href.endswith(tail) and href[:-len(tail)].endswith("/"):
            return href[:-len(tail)]
    if unquote(href).endswith(path):
        # encoded another way: cut as many characters as the decoded path needs
        for cut in range(len(href) - 1, 0, -1):
            if href[cut - 1] == "/" and unquote(href[cut:]) == path:
                return href[:cut]
    return None


def _path_of(result) -> str:
    return getattr(result, "path", result)


class Zim:
    def __init__(self, path: Path, archive: _Archive):
        self.file = Path(path)
        self.name = self.file.name
        self._archive = archive
        self._found: dict[str, tuple[int, list[str]]] = {}  # searches already run
        # printed and written into headers: one line, no control characters
        self.scraper = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ",
                                       self.metadata("Scraper") or "").split())
        self.source = self.metadata("Source") or ""
        try:
            self.date = archive_date(self.metadata("Date") or "")
        except ValueError:
            raise BadZim(f"{path} has no usable Date in its metadata") from None
        self.entry_count = archive.entry_count
        made_by = self.scraper.lower()
        crawl = "zimit" in made_by or "warc2zim" in made_by
        if crawl and not self.has(CRAWL_MARK):
            raise BadZim(f"{path} was made by {self.scraper}, an older zimit whose layout "
                         "is not supported")
        self.kind = "crawl" if crawl else "wiki"
        self.known_scraper = crawl or "mwoffliner" in made_by
        self.main = None
        if archive.has_main_entry:
            entry = archive.main_entry
            for _ in range(20):
                if not entry.is_redirect:
                    self.main = entry.path
                    break
                entry = entry.get_redirect_entry()

    @_guarded
    def paths(self) -> Iterator[str]:
        """Every entry's path, redirects included, in path order."""
        for index in range(self.entry_count):
            yield self._archive.get_entry_by_id(index).path

    @_guarded
    def metadata(self, key: str) -> str | None:
        if key not in self._archive.metadata_keys:
            return None
        return bytes(self._archive.get_metadata(key)).decode("utf-8", "replace")

    @_guarded
    def has(self, path: str) -> bool:
        return bool(path) and self._archive.has_entry_by_path(path)

    @_guarded
    def _entry(self, path: str):
        """The libzim entry after redirects, or None."""
        if not self.has(path):
            return None
        entry = self._archive.get_entry_by_path(path)
        for _ in range(20):
            if not entry.is_redirect:
                return entry
            entry = entry.get_redirect_entry()
        return None

    @_guarded
    def is_redirect(self, path: str) -> bool:
        return self.has(path) and self._archive.get_entry_by_path(path).is_redirect

    def resolve(self, path: str) -> str | None:
        entry = self._entry(path)
        return entry.path if entry is not None else None

    def is_html(self, path: str) -> bool:
        """Whether the entry is a page, not a file such as an image or a PDF."""
        entry = self.entry(path)
        return entry is not None and entry.mimetype.lower().startswith(HTML_TYPES)

    @_guarded
    def entry(self, path: str) -> Entry | None:
        entry = self._entry(path)
        if entry is None:
            return None
        item = entry.get_item()
        return Entry(entry.path, entry.title, item.mimetype, item.size)

    @_guarded
    def read(self, path: str, max_size: int | None = None) -> bytes | None:
        """The entry's body; None when it is absent or larger than max_size."""
        entry = self._entry(path)
        if entry is None:
            return None
        item = entry.get_item()
        if max_size is not None and item.size > max_size:
            return None
        return bytes(item.content)

    def text(self, path: str, max_size: int | None = None) -> str:
        """The entry as text; empty when it is absent or larger than the limit."""
        body = self.read(path, MAX_TEXT if max_size is None else max_size)
        return body.decode("utf-8", "replace") if body is not None else ""

    @_guarded
    def under(self, prefix: str) -> Iterator[str]:
        """The paths of the entries whose path starts with prefix, in path order.

        Entries are stored sorted by path, so the first is found by halving.
        """
        get = self._archive.get_entry_by_id
        low, high = 0, self._archive.entry_count
        while low < high:
            middle = (low + high) // 2
            if get(middle).path < prefix:
                low = middle + 1
            else:
                high = middle
        for index in range(low, self._archive.entry_count):
            path = get(index).path
            if not path.startswith(prefix):
                return
            yield path

    @_guarded
    def suggest(self, phrase: str, limit: int = 10) -> list[str]:
        found = SuggestionSearcher(self._archive).suggest(phrase)
        return [_path_of(r) for r in found.get_results(0, limit)]

    @_guarded
    def search(self, phrase: str, limit: int) -> list[str]:
        """Full-text hits, best first, as entry paths. A search is run once and kept."""
        if not self._archive.has_fulltext_index:
            return []
        kept = self._found.get(phrase)
        if kept is None or kept[0] < limit:
            found = Searcher(self._archive).search(Query().set_query(phrase))
            kept = (limit, [_path_of(r) for r in found.get_results(0, limit)])
            self._found[phrase] = kept
        return kept[1][:limit]

    def addresses(self, start: str, max_size: int | None = None) -> Addresses:
        """Where this ZIM's entries live on the web, read from the start page."""
        path = self.resolve(start)
        base = canonical_base(self.text(path, max_size), path) if path else None
        own = self.source.split("://")[-1].split("/")[0].strip().lower()
        if base is not None:
            # the page is the ZIM's own word for where it lives: believe it only
            # for a web address, and only on the site the ZIM says it is from
            try:
                parts = urlsplit(base)
                host = parts.netloc.lower()
            except ValueError:
                parts, host = None, ""
            if parts is None or parts.scheme not in ("http", "https") or not host \
                    or "@" in host or (own and host != own):
                base = None
        if base is None:
            if not own:
                raise BadZim(f"{self.name} does not say which site it is from")
            base = f"https://{own}/"
        return Addresses(base)


@contextmanager
def open_zim(path: Path):
    try:
        archive = _Archive(str(path))
    except Exception as exc:  # libzim raises plain RuntimeError and others
        raise BadZim(f"{path} is not a ZIM file that can be read: {exc}") from None
    yield Zim(Path(path), archive)


def is_article(path: str) -> bool:
    """Whether an entry path names an article, not a page of another namespace or a file."""
    return not path.startswith(NAMESPACES) and not path.startswith("_")


def find_entry(zim: Zim, addresses: Addresses, url: str) -> str | None:
    """The entry a web address stands for, or None.

    An address is tried as written and then in the forms that tidying an
    address loses: a question mark that is part of a title, a final slash,
    and a final index.html.
    """
    try:
        there = urlsplit(url)
    except ValueError:
        return None
    plain = addresses.path(there._replace(query="", fragment="").geturl())
    if plain is None:
        return None
    first = [f"{plain}?{unquote(there.query)}"] if there.query else []
    first.append(plain)
    for path in first + [p + tail for p in first
                         for tail in ("/", "/index.html", "/index.htm", "?")]:
        if zim.has(path):
            return path
    return None


def _local(reference: str) -> bool:
    reference = reference.strip()
    return bool(reference) and not reference.startswith(("#", "//")) \
        and not _SCHEME.match(reference)


def link_paths(root) -> list[str]:
    """The entry paths the links under a parsed element name, as written, in page order."""
    paths = []
    for anchor in root.select("a[href]"):
        href = anchor["href"].strip()
        if not _local(href):
            continue
        href = href.split("#", 1)[0].split("?", 1)[0]
        while href.startswith(("./", "../")):
            href = href.split("/", 1)[1]
        if href:
            paths.append(unquote(href))
    return paths


def links_in(zim: Zim, root) -> list[str]:
    """The entries the links under a parsed element lead to, redirects followed, each once."""
    seen: dict[str, None] = {}
    for path in link_paths(root):
        resolved = zim.resolve(path)
        if resolved is not None:
            seen.setdefault(resolved)
    return list(seen)


def links_of(zim: Zim, html: str, within: str | None = None) -> list[str]:
    """The entries a page links to, redirects followed, each once, in page order.

    within is a CSS selector; only links inside the element it finds count.
    """
    soup = BeautifulSoup(html, "lxml")
    root = soup.select_one(within) if within else soup
    return links_in(zim, root) if root is not None else []


@dataclass
class ZimStats:
    missing: list[str] = field(default_factory=list)    # addresses needed but not in the ZIM
    too_large: list[str] = field(default_factory=list)  # addresses over the size limit


def css_references(css: str) -> list[str]:
    """What a style sheet loads: its url() and @import targets, as written."""
    found = [(m.start(), next(g for g in m.groups() if g is not None))
             for pattern in (_CSS_URL, _CSS_IMPORT) for m in pattern.finditer(css)]
    return [ref.strip() for _, ref in sorted(found)
            if _local(ref) and not ref.strip().lower().startswith("data:")]


def _needed(soup) -> list[str]:
    found = []
    for tag in soup.find_all(True):
        name = tag.name
        if name in _SRC_TAGS and tag.get("src"):
            found.append(tag["src"])
        if tag.get("srcset"):
            found += [part.split()[0] for part in tag["srcset"].split(",") if part.strip()]
        if name == "video" and tag.get("poster"):
            found.append(tag["poster"])
        if name == "link" and tag.get("href") and _LINK_RELS & {
                r.lower() for r in (tag.get("rel") or [])}:
            found.append(tag["href"])
        if name == "style":
            found += css_references(tag.get_text())
        if tag.get("style"):
            found += css_references(tag["style"])
    return [ref.strip() for ref in found
            if _local(ref) and not ref.strip().lower().startswith("data:")]


def needed_files(html: str) -> list[str]:
    """The files a page loads: images, style sheets, scripts and the like, as written."""
    return _needed(BeautifulSoup(html, "lxml"))


def content_type(mimetype: str) -> str:
    # the ZIM's own word goes into a header line: no control characters
    mimetype = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", mimetype).split())
    if mimetype.startswith("text/") and "charset" not in mimetype.lower():
        return f"{mimetype}; charset=utf-8"
    return mimetype


def answer(url: str, date: str, mimetype: str, body: bytes, remember) -> Record:
    """A stored entry as the web answer it stands for."""
    kind = content_type(mimetype)
    sha = hashlib.sha256(body).hexdigest()
    remember(sha, body, kind)
    return Record("", url, date, 200, [["Content-Type", kind]], body, False, sha)


def moved(url: str, date: str, target: str) -> Record:
    """A redirect entry as a web redirect."""
    return Record("", url, date, 301, [["Location", target]], None, False, None)


def records(zim: Zim, addresses: Addresses, pages: list[str], *, max_size: int,
            stats: ZimStats, remember) -> Iterator[Record]:
    """The listed pages and every file they need, as web answers, each once.

    pages are entry paths; one that is a redirect gives a redirect and its
    target. A redirect that a page links to is also given when it leads to a
    listed page, so links through it stay inside what is imported.
    remember(sha256, body, content_type) is called for each body.
    """
    done: set[str] = set()
    files: deque[str] = deque()
    folders: set[str] = set()      # resource folders whose scripts were all taken
    hops: dict[str, str] = {}      # redirect path -> target path
    linked: dict[str, None] = {}   # paths the pages link to, as written
    targets: list[str] = []
    for listed in pages:
        target = zim.resolve(listed)
        if target is None:
            stats.missing.append(addresses.address(listed))
            continue
        if target != listed:
            hops[listed] = target
        if target not in targets:
            targets.append(target)

    def body_of(path: str) -> tuple[str, bytes] | None:
        entry = zim.entry(path)
        if entry is None:
            stats.missing.append(addresses.address(path))
            return None
        if entry.size > max_size:
            stats.too_large.append(addresses.address(path))
            return None
        return entry.mimetype, zim.read(path, max_size)

    def queue(owner: str, references: list[str]) -> None:
        for reference in references:
            url = urljoin(addresses.address(owner), reference).split("#")[0]
            # a file kept without its query string is still the file; one that is
            # not there at all is queued under its plain path, to be counted
            path = find_entry(zim, addresses, url) or addresses.path(url.split("?")[0])
            if path and path not in done:
                files.append(path)

    for path in targets:
        done.add(path)
        got = body_of(path)
        if got is None:
            continue
        mimetype, body = got
        yield answer(addresses.address(path), zim.date, mimetype, body, remember)
        if not mimetype.lower().startswith(HTML_TYPES):
            continue  # a listed file, such as a PDF: nothing in it to follow
        soup = BeautifulSoup(body, "lxml")
        queue(path, _needed(soup))
        for name in link_paths(soup):
            linked.setdefault(name)
    while files:
        path = files.popleft()
        if path in done:
            continue
        done.add(path)
        resolved = zim.resolve(path)
        if resolved is not None and resolved != path:
            hops[path] = resolved
            if resolved in done:
                continue
            done.add(resolved)
        got = body_of(resolved or path)
        if got is None:
            continue
        mimetype, body = got
        yield answer(addresses.address(resolved or path), zim.date, mimetype, body, remember)
        if mimetype.startswith("text/css"):
            queue(resolved or path, css_references(body.decode("utf-8", "replace")))
        folder = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
        if "javascript" in mimetype and folder.startswith("_") and folder not in folders:
            # a wiki's loader script asks for the others in its folder by name, so
            # nothing in the page says which: take the folder's scripts with it
            folders.add(folder)
            for other in zim.under(folder):
                found = zim.entry(other) if other not in done else None
                if found is not None and "javascript" in found.mimetype:
                    files.append(other)
    wanted = set(targets)
    for name in linked:
        if name not in hops and zim.is_redirect(name) and zim.resolve(name) in wanted:
            hops[name] = zim.resolve(name)
    for name, target in hops.items():
        yield moved(addresses.address(name), zim.date, addresses.address(target))


# --- a whole ZIM

def scheme_of(zim: Zim, max_size: int | None = None) -> str:
    """http or https: for a crawl, what its start page was fetched over."""
    if zim.kind == "crawl":
        named = zimcrawl.inserted_address(zim.text(zim.main, max_size)) if zim.main else None
        try:
            return urlsplit(named).scheme if named else "https"
        except ValueError:
            return "https"
    return urlsplit(_wiki_addresses(zim, max_size).base).scheme


def _is_page(zim: Zim, path: str, host: str | None) -> bool:
    """Whether an entry is one of the ZIM's pages: host is the crawl's own, None for a wiki."""
    if host is None:
        if not is_article(path):
            return False
    elif not path.startswith(host + "/"):
        return False
    if zim.is_redirect(path):
        return False
    entry = zim.entry(path)
    return entry is not None and entry.mimetype.lower().startswith(HTML_TYPES)


def _candidates(zim: Zim) -> Iterator[str]:
    if zim.kind == "crawl":
        if zim.main is None:
            return
        host = zim.main.split("/", 1)[0]
        for path in zim.under(host + "/"):
            if _is_page(zim, path, host):
                yield path
    else:
        for path in zim.paths():
            if _is_page(zim, path, None):
                yield path


def count_pages(zim: Zim, limit: int) -> int:
    """How many pages the ZIM has, counted no further than limit + 1. No body is read."""
    count = 0
    for _ in _candidates(zim):
        count += 1
        if count > limit:
            break
    return count


def _wiki_addresses(zim: Zim, max_size: int | None = None) -> Addresses:
    first = zim.main if zim.main and is_article(zim.main) else next(_candidates(zim), None)
    if first is None:
        raise BadZim(f"{zim.name} holds no pages")
    return zim.addresses(first, max_size)


def _title(zim: Zim, path: str) -> str | None:
    entry = zim.entry(path)
    title = " ".join(entry.title.split()) if entry else ""
    if not title or title == path or title == path.rstrip("/").rsplit("/", 1)[-1]:
        return None  # nothing better than the path: the page's own title will do
    return title


def whole_pages(zim: Zim, max_size: int | None = None) -> list[ListedPage]:
    """Every page of the ZIM, in print order, with its address and title.

    A crawl gives the start page's host only, in the order pages are first
    linked from the start page, then the ones nothing links to. A wiki gives
    its articles: the start page, then by title. No page larger than max_size
    is read.
    """
    found = list(_candidates(zim))
    if zim.kind == "crawl":
        scheme = scheme_of(zim, max_size)
        wanted, order = set(found), []
        queue = deque([zim.main] if zim.main in wanted else [])
        seen = set(queue)
        while queue:
            path = queue.popleft()
            order.append(path)
            soup = BeautifulSoup(zim.text(path, max_size), "lxml")
            for anchor in soup.select("a[href]"):
                real = zimcrawl.restore_reference(path, anchor["href"], scheme)
                if not real.startswith(("http://", "https://")):
                    continue
                try:
                    target = zim.resolve(zimcrawl.path_of(real.split("#", 1)[0]))
                except ValueError:
                    continue  # not an address at all
                if target in wanted and target not in seen:
                    seen.add(target)
                    queue.append(target)
        order += sorted(wanted - seen)
        return [ListedPage(_crawl_address(zim, path, scheme, max_size=max_size),
                           _title(zim, path), None) for path in order]
    if not found:
        return []
    where = _wiki_addresses(zim, max_size)
    start = zim.main if zim.main in found else None
    rest = sorted((p for p in found if p != start),
                  key=lambda p: ((zim.entry(p).title or p).casefold(), p))
    return [ListedPage(where.address(path), _title(zim, path), None)
            for path in ([start] if start else []) + rest]


def _crawl_address(zim: Zim, path: str, scheme: str, html: str | None = None,
                   max_size: int | None = None) -> str:
    """A crawl entry's address: the one its page names, else its path under the scheme."""
    entry = zim.entry(path)
    if entry is not None and entry.mimetype.lower().startswith(HTML_TYPES):
        named = zimcrawl.inserted_address(
            html if html is not None else zim.text(path, max_size))
        # believed only as this entry's own address: same host, a web address
        try:
            parts = urlsplit(named) if named else None
        except ValueError:
            parts = None
        if parts is not None and parts.scheme in ("http", "https") \
                and parts.netloc == path.split("/", 1)[0]:
            return named
    return zimcrawl.address_of(path, scheme)


def whole_records(zim: Zim, *, max_size: int, stats: ZimStats, remember) -> Iterator[Record]:
    """Every entry of the ZIM as a web answer, redirects as redirects.

    In a crawl the helper scripts are left out, and pages and style sheets
    are given with their real addresses restored.
    """
    crawl = zim.kind == "crawl"
    scheme = scheme_of(zim, max_size)
    where = None if crawl else _wiki_addresses(zim, max_size)

    def address(path: str) -> str:
        if not crawl:
            return where.address(path)
        return _crawl_address(zim, path, scheme, max_size=max_size)

    for path in zim.paths():
        if crawl and (path.startswith(zimcrawl.HELPERS) or path == "mainPage"):
            continue
        if zim.is_redirect(path):
            target = zim.resolve(path)
            if target is not None:
                yield moved(zimcrawl.address_of(path, scheme) if crawl else where.address(path),
                            zim.date, address(target))
            continue
        entry = zim.entry(path)
        if entry is None:
            continue
        if entry.size > max_size:
            stats.too_large.append(address(path))
            continue
        body = zim.read(path, max_size)
        kind = entry.mimetype.lower()
        url = None
        if crawl and kind.startswith(HTML_TYPES):
            text = body.decode("utf-8", "replace")
            url = _crawl_address(zim, path, scheme, text)
            body = zimcrawl.restore_html(text, path, scheme).encode("utf-8")
        elif crawl and kind.startswith("text/css"):
            body = zimcrawl.restore_css(body.decode("utf-8", "replace"), path,
                                        scheme).encode("utf-8")
        elif crawl and "javascript" in kind:
            body = zimcrawl.without_helper_import(body)
        yield answer(url or address(path), zim.date, entry.mimetype, body, remember)
