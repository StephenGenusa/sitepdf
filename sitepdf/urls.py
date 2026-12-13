"""URL normalization and scope rules."""
import re
from dataclasses import dataclass
from urllib.parse import (parse_qsl, quote, urldefrag, urlencode, urljoin,
                          urlsplit, urlunsplit)

TRACKING_PARAMS = {"fbclid", "gclid", "ref"}

NON_HTML_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
    ".pdf", ".xml", ".css", ".js", ".json", ".txt", ".md", ".mp4", ".mp3",
    ".zip", ".gz", ".ipynb", ".yml", ".yaml", ".csv", ".woff", ".woff2",
}


def normalize_url(url: str, base: str | None = None) -> str:
    if base:
        url = urljoin(base, url)
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    head, _, last = path.rpartition("/")
    if last.lower() in ("index.html", "index.htm"):
        path = head.rstrip("/")
    pairs = sorted(
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not (k.lower().startswith("utm_") or k.lower() in TRACKING_PARAMS))
    query = urlencode(pairs, quote_via=quote)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


def try_normalize(url: str, base: str | None = None) -> str | None:
    try:
        return normalize_url(url, base=base)
    except ValueError:  # malformed URL, such as a broken IPv6 host
        return None


def try_raw(href: str, base: str | None = None) -> str | None:
    """Absolute URL as written (fragment removed), or None when it is malformed."""
    if try_normalize(href, base=base) is None:
        return None
    return urldefrag(urljoin(base, href) if base else href).url


def bare_host(netloc: str) -> str:
    # "user:password@host": what stands before the @ is not the host
    host = netloc.lower().rsplit("@", 1)[-1].split(":", 1)[0]
    return host.removeprefix("www.")


def plain_host_part(parts) -> bool:
    """False when the host part holds a user name, a password or a backslash.

    A browser reads a backslash as a slash, so "https://other\\@site/" goes to
    other while this module would read site. Such an address is never in scope.
    """
    return "@" not in parts.netloc and "\\" not in parts.netloc


def normalize_scope_prefix(prefix: str) -> str:
    prefix = "/" + prefix.strip().strip("/")
    return prefix if prefix == "/" else prefix + "/"


def default_scope_prefix(url: str) -> str:
    # use the raw URL: normalize_url drops the trailing slash that marks a folder
    path = urlsplit(url).path or "/"
    if not path.endswith("/"):
        path = path.rsplit("/", 1)[0] + "/"
    return path


def looks_like_a_file(path: str) -> bool:
    """Whether an address ends like a file that is not a page, e.g. .png or .md."""
    return any(path.lower().endswith(ext) for ext in NON_HTML_EXTENSIONS)


@dataclass(frozen=True)
class Scope:
    host: str
    prefix: str = "/"
    includes: tuple[str, ...] = ()
    excludes: tuple[str, ...] = ()
    # addresses that are pages even though they end like a file, because a
    # page list names them or the archive holds them: GitHub shows
    # docs/build.md as a page, and Wikipedia has an article called Node.js
    pages: frozenset[str] = frozenset()

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return False
        if not plain_host_part(parts):
            return False
        if bare_host(parts.netloc) != bare_host(self.host):
            return False
        path = parts.path or "/"
        if not (path.rstrip("/") + "/").startswith(self.prefix):
            return False
        lower = path.lower()
        if url not in self.pages and looks_like_a_file(lower):
            return False
        if self.includes and not any(re.search(p, url) for p in self.includes):
            return False
        return not any(re.search(p, url) for p in self.excludes)
