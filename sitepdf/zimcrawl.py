"""Undo what warc2zim does to a crawled site when it writes a ZIM.

zimit stores each response under host/path, puts a block of helper scripts at
the top of every page, and rewrites the references in HTML and CSS into
relative paths between entries. The functions here turn paths back into web
addresses and references back into the addresses they stood for. They work on
text only; nothing here opens a ZIM.
"""
import html
import re
from urllib.parse import quote, unquote, urljoin, urlsplit

HELPERS = "_zim_static/"


class BadZim(Exception):
    """The file cannot be read as a ZIM, or lacks what is needed to use it."""


_BLOCK_START, _BLOCK_END = "<!-- WB Insert -->", "<!-- End WB Insert -->"
_QUOTED_ADDRESS = re.compile(r"""["'](https?://[^"'\s]{1,4000})["']""")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_PATH_SAFE = "/:@!$&'()*+,;=-._~"
_QUERY_SAFE = _PATH_SAFE + "?%"
# Every pattern below is written so that text from a ZIM cannot make it slow:
# possessive repeats (no backtracking) and a bound on how far one match looks.
_TAG_NAME = re.compile(r"<([a-zA-Z][a-zA-Z0-9]*+)")
_TAG_STOP = re.compile(r"""[<>"']""")
_SIMPLE_TAG = re.compile(r"<[a-zA-Z][^<>]*+>")
_END = {"script": re.compile(r"</script\s*+>", re.I), "style": re.compile(r"</style\s*+>", re.I)}
# one attribute with a value; a quoted value is taken whole, so nothing inside it is
# ever read as another attribute
_ATTR = re.compile(r"""(\s++[^\s=<>"'/]++\s*+=\s*+)("[^"]*+"|'[^']*+'|[^\s"'<>`]++)""")
_ATTR_NAME = re.compile(r"[^\s=]++")
_ADDRESS_ATTRS = {"href", "src", "action", "poster", "data-src", "xlink:href", "background"}
_SRCSET_ATTRS = {"srcset", "imagesrcset"}
_REFRESH = re.compile(r"""\shttp-equiv\s*+=\s*+["']?refresh\b""", re.I)
_REFRESH_URL = re.compile(r"""\A(\s*+[\d.]*+\s*+[;,]\s*+(?:url\s*+=\s*+)?)(["']?)(.*?)\2\s*\Z""",
                          re.I | re.S)
_CSS_URL = re.compile(
    r"""(url\(\s*+)("[^"\n]{0,4000}+"|'[^'\n]{0,4000}+'|[^)"'\s]{0,4000}+)(\s*+\))""", re.I)
_CSS_IMPORT = re.compile(
    r"""(@import\s++)("[^"\n]{0,4000}+"|'[^'\n]{0,4000}+')()""", re.I)


def _block(page: str) -> tuple[int, int] | None:
    """Where the inserted block starts and ends in the page; None without one."""
    start = page.find(_BLOCK_START)
    if start < 0:
        return None
    end = page.find(_BLOCK_END, start)
    return (start, end + len(_BLOCK_END)) if end >= 0 else None


_HELPER_IMPORT = re.compile(
    rb'\A\s*import\s*\{[^}]*\}\s*from\s*"[^"\n]*_zim_static/__wb_module_decl\.js";?[ \t]*\r?\n?')


def without_helper_import(script: bytes) -> bytes:
    """A module script without the first line warc2zim adds to load its helper."""
    return _HELPER_IMPORT.sub(b"", script, count=1)


def inserted_address(page: str) -> str | None:
    """The page's original address, which the inserted block holds; None without a block."""
    span = _block(page)
    if span is None:
        return None
    found = _QUOTED_ADDRESS.search(page, span[0], span[1])
    return found.group(1) if found else None


def address_of(path: str, scheme: str) -> str:
    """The web address an entry path stands for. What follows the first ? is the query."""
    plain, mark, query = path.partition("?")
    return (f"{scheme}://{quote(plain, safe=_PATH_SAFE)}"
            + (mark + quote(query, safe=_QUERY_SAFE) if mark else ""))


def path_of(url: str) -> str:
    """The entry path of a web address: host, path and query string as plain text."""
    parts = urlsplit(url)
    return (parts.netloc + unquote(parts.path)
            + (f"?{unquote(parts.query)}" if parts.query else ""))


def restore_reference(entry_path: str, reference: str, scheme: str) -> str:
    """A rewritten reference inside an entry, as the real address it stood for.

    A reference that is already absolute, a fragment, or not a web reference
    at all is returned as it is.
    """
    text = reference.strip()
    if not text or text.startswith(("#", "/")) or _SCHEME.match(text):
        return reference  # "/x" is from the site's root, which the real address gives
    text, mark, fragment = text.partition("#")
    here = "http://x/" + quote(entry_path.partition("?")[0], safe="/")
    try:
        resolved = urlsplit(urljoin(here, text))
    except ValueError:
        return reference
    path = unquote(resolved.path).lstrip("/")
    if resolved.query:
        path += "?" + unquote(resolved.query)
    if not path:
        return reference
    return address_of(path, scheme) + mark + fragment


def _quoted(value: str) -> tuple[str, str]:
    """(the quote mark or nothing, what is inside it)."""
    if value[:1] in "\"'" and len(value) > 1:
        return value[0], value[1:-1]
    return "", value


def restore_css(css: str, entry_path: str, scheme: str) -> str:
    """A style sheet with its url() and @import references as real addresses."""
    def fix(match):
        mark, inner = _quoted(match.group(2))
        return (match.group(1) + mark + restore_reference(entry_path, inner, scheme)
                + mark + match.group(3))

    return _CSS_IMPORT.sub(fix, _CSS_URL.sub(fix, css))


def _restore_srcset(value: str, entry_path: str, scheme: str) -> str:
    """Each image address in a srcset value, restored. An address may hold commas."""
    out, at, size = [], 0, len(value)
    while at < size:
        while at < size and (value[at].isspace() or value[at] == ","):
            at += 1
        end = at
        while end < size and not value[end].isspace():
            end += 1
        if end == at:
            break
        url, more = value[at:end], True
        if url.endswith(",") and not url.startswith("data:"):
            url, more = url.rstrip(","), False   # "a.png, b.png": no descriptor follows
        at = end
        descriptor = ""
        if more:
            comma = value.find(",", at)
            comma = size if comma < 0 else comma
            descriptor = " ".join(value[at:comma].split())
            at = comma
        if url:
            out.append(restore_reference(entry_path, url, scheme)
                       + (" " + descriptor if descriptor else ""))
    return ", ".join(out)


def _restore_refresh(value: str, entry_path: str, scheme: str) -> str:
    found = _REFRESH_URL.match(value)
    if found is None:
        return value
    return (found.group(1) + found.group(2)
            + restore_reference(entry_path, found.group(3), scheme) + found.group(2))


def _restore_tag(tag: str, name: str, entry_path: str, scheme: str) -> str:
    refresh = name == "meta" and _REFRESH.search(tag) is not None

    def fix(match):
        attr = _ATTR_NAME.search(match.group(1)).group(0).lower()
        if attr in _ADDRESS_ATTRS or (attr == "data" and name == "object"):
            change = restore_reference
        elif attr in _SRCSET_ATTRS:
            change = lambda path, value, s: _restore_srcset(value, path, s)  # noqa: E731
        elif attr == "style":
            change = lambda path, value, s: restore_css(value, path, s)      # noqa: E731
        elif attr == "content" and refresh:
            change = lambda path, value, s: _restore_refresh(value, path, s)  # noqa: E731
        else:
            return match.group(0)
        mark, inner = _quoted(match.group(2))
        plain = html.unescape(inner)   # the value as the browser reads it
        new = change(entry_path, plain, scheme)
        if new == plain:
            return match.group(0)
        new = html.escape(new, quote=False)
        if mark == "'":
            new = new.replace("'", "&#x27;")
        else:
            mark, new = '"', new.replace('"', "&quot;")
        return match.group(1) + mark + new + mark

    return _ATTR.sub(fix, tag)


class _Tags:
    """Finds where a tag ends, allowing > inside a quoted attribute value.

    Looking past quotes can run far on broken markup, so the characters looked
    at in vain are counted; past a budget every tag ends at its first >.
    """

    def __init__(self, text: str):
        self.text = text
        self.budget = 2 * len(text) + 65536

    def end(self, at: int) -> int | None:
        """The position after the tag that starts at at, or None when it is no tag."""
        text = self.text
        if self.budget > 0:
            look = at + 1
            while True:
                stop = _TAG_STOP.search(text, look)
                if stop is None or stop.group(0) == "<":
                    self.budget -= (stop.start() if stop else len(text)) - at
                    break
                if stop.group(0) == ">":
                    return stop.end()
                close = text.find(stop.group(0), stop.end())
                if close < 0:
                    self.budget -= len(text) - at
                    break
                look = close + 1
        simple = _SIMPLE_TAG.match(text, at)
        return simple.end() if simple else None


def restore_html(page: str, entry_path: str, scheme: str) -> str:
    """A page without the inserted block, its references as real addresses.

    Only tags and style blocks are touched: text, comments and script bodies
    stay as they are. The page is read once from start to end.
    """
    span = _block(page)
    if span is not None:
        end = span[1]
        while end < len(page) and page[end].isspace():
            end += 1
        page = page[:span[0]] + page[end:]
    out, at, size = [], 0, len(page)
    tags = _Tags(page)
    while at < size:
        less = page.find("<", at)
        if less < 0:
            break
        out.append(page[at:less])
        at = less
        if page.startswith("<!--", at):
            close = page.find("-->", at + 4)
            if close < 0:
                break  # an unclosed comment takes the rest of the page
            out.append(page[at:close + 3])
            at = close + 3
            continue
        named = _TAG_NAME.match(page, at)
        end = tags.end(at) if named else None
        if end is None:
            out.append("<")
            at += 1
            continue
        name = named.group(1).lower()
        out.append(_restore_tag(page[at:end], name, entry_path, scheme))
        at = end
        closer = _END.get(name)
        if closer is not None:
            close = closer.search(page, at)
            stop = close.start() if close else size
            body = page[at:stop]
            out.append(restore_css(body, entry_path, scheme) if name == "style" else body)
            at = stop
    out.append(page[at:])
    return "".join(out)
