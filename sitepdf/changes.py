"""Decide whether a page changed, and whether a stored file can be reused."""
import hashlib
import re
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from sitepdf.archive import AssetVersionRow
from sitepdf.headers import as_dict

# headers that describe the original transfer, not the content; Playwright hands
# over decoded bodies, so passing these back would break the page
DROP_HEADERS = {"content-encoding", "content-length", "transfer-encoding",
                "connection", "keep-alive", "set-cookie", "alt-svc",
                "strict-transport-security", "content-security-policy",
                "content-security-policy-report-only", "content-range",
                "accept-ranges", "content-md5", "digest", "content-digest",
                "repr-digest", "cross-origin-embedder-policy",
                "cross-origin-opener-policy", "cross-origin-resource-policy",
                "x-frame-options", "report-to", "nel", "clear-site-data"}


def content_hash(html: str, selector: str) -> str | None:
    node = BeautifulSoup(html, "lxml").select_one(selector)
    if node is None:
        return None
    for tag in node(["script", "style"]):  # inline build ids and nonces are not content
        tag.decompose()
    text = " ".join(node.get_text(" ", strip=True).split())
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_hash_part(part: str) -> bool:
    if len(part) < 8:
        return False
    has_digit = re.search(r"\d", part) is not None
    if re.fullmatch(r"[0-9a-f]+", part):  # lower-case hex, e.g. a1b2c3d4
        return has_digit and re.search(r"[a-f]", part) is not None
    if re.fullmatch(r"[0-9A-Za-z]+", part):  # Vite style, e.g. BcD3fG7h
        # a run of 4+ letters reads as a word (iPhone15Pro, HTML5Logo), not a hash
        return (has_digit and re.search(r"[a-z]", part) is not None
                and re.search(r"[A-Z]", part) is not None
                and re.search(r"[A-Za-z]{4,}", part) is None)
    return False


def is_fingerprinted(url: str) -> bool:
    name = urlsplit(url).path.rsplit("/", 1)[-1]
    parts = re.split(r"[.\-~]", name)
    if len(parts) < 2:
        return False  # no extension
    return any(_is_hash_part(p) for p in parts[:-1])  # the last part is the extension


def should_reuse(url: str, newest: AssetVersionRow | None, now: datetime,
                 max_age: timedelta) -> bool:
    if newest is None or newest.skipped or newest.sha256 is None:
        return False
    if newest.status_code >= 500 or 300 <= newest.status_code < 400:
        return False
    if newest.status_code == 429:
        return False  # the server's refusal, not the file
    if is_fingerprinted(url):
        return True
    return now - datetime.fromisoformat(newest.checked_at) < max_age


def replay_headers(headers) -> dict:
    """The headers to hand the browser, from stored pairs or an older stored dict."""
    return {k: v for k, v in as_dict(headers).items() if k not in DROP_HEADERS}
