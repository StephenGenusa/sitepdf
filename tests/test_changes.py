from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sitepdf.archive import AssetVersionRow
from sitepdf.changes import (content_hash, is_fingerprinted, replay_headers,
                             should_reuse)

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 10, 14, 12, 0, tzinfo=timezone.utc)
WEEK = timedelta(days=7)


def docusaurus() -> str:
    return (FIXTURES / "docusaurus_sample.html").read_text(encoding="utf-8")


def test_content_hash_ignores_changes_outside_the_article():
    html = docusaurus()
    chrome_changed = html.replace("vLLM SR</b>", "vLLM Semantic Router</b>").replace(
        '<footer class="footer">',
        '<script src="/assets/js/main.1234abcd.js"></script><footer class="footer">')
    assert chrome_changed != html
    assert content_hash(html, "article") == content_hash(chrome_changed, "article")


def test_content_hash_ignores_inline_scripts_inside_the_article():
    before = '<main><p>Same text.</p><script>window.build = "a1b2c3";</script></main>'
    after = '<main><p>Same text.</p><script>window.build = "9z8y7x";</script></main>'
    assert content_hash(before, "main") == content_hash(after, "main")


def test_content_hash_changes_with_article_text():
    html = docusaurus()
    revised = html.replace("Intro text.", "Intro text, revised.")
    assert revised != html
    assert content_hash(html, "article") != content_hash(revised, "article")


def test_content_hash_collapses_whitespace_and_handles_missing_selector():
    assert content_hash("<main><p>a   b</p></main>", "main") == \
        content_hash("<main><p>a b</p>\n</main>", "main")
    assert content_hash("<body><p>x</p></body>", "article") is None


@pytest.mark.parametrize("url,expected", [
    ("https://e.com/assets/js/main.a1b2c3d4.js", True),
    ("https://e.com/assets/js/runtime~main.5e6f7a8b.js", True),
    ("https://e.com/assets/js/814f3328.12ab34cd.js", True),
    ("https://e.com/assets/index-BcD3fG7h.js", True),
    ("https://e.com/style.css", False),
    ("https://e.com/img/logo.svg", False),
    ("https://e.com/js/semantic-router-overview.js", False),
    ("https://e.com/app.js?v=1234abcd", False),
    ("https://e.com/assets/js/17896441.a2b3c4d5.js", True),
    ("https://e.com/assets/js/deadbeefcafe.js", False),
    ("https://e.com/bootstrap5.min.css", False),
    ("https://e.com/html5shiv.min.js", False),
    ("https://e.com/logo_2024_final.png", False),
    ("https://e.com/IMG_20240101.jpg", False),
    ("https://e.com/report_2024.pdf", False),
    ("https://e.com/20240101.css", False),
    ("https://e.com/banner2024.jpg", False),
    ("https://e.com/iPhone15Pro.png", False),
    ("https://e.com/OAuth2Flow.svg", False),
    ("https://e.com/HTML5Logo.svg", False),
])
def test_is_fingerprinted(url, expected):
    assert is_fingerprinted(url) is expected


def stored(url: str, *, status: int = 200, checked: str = "2026-10-13T12:00:00+00:00",
           sha: str | None = "abc", skipped: bool = False) -> AssetVersionRow:
    return AssetVersionRow(id=1, url=url, fetched_at="2025-01-01T00:00:00+00:00",
                           checked_at=checked, sha256=sha, content_type="text/css",
                           status_code=status, headers={}, etag=None,
                           last_modified=None, skipped=skipped)


def test_recently_confirmed_file_is_reused():
    url = "https://e.com/style.css"
    assert should_reuse(url, stored(url), NOW, WEEK)


def test_old_plain_file_is_fetched_again():
    url = "https://e.com/style.css"
    assert not should_reuse(url, stored(url, checked="2026-09-01T00:00:00+00:00"),
                            NOW, WEEK)


def test_fingerprinted_file_is_reused_regardless_of_age():
    url = "https://e.com/assets/js/main.a1b2c3d4.js"
    assert should_reuse(url, stored(url, checked="2025-01-01T00:00:00+00:00"),
                        NOW, WEEK)


def test_missing_skipped_and_server_error_files_are_never_reused():
    url = "https://e.com/style.css"
    assert not should_reuse(url, None, NOW, WEEK)
    assert not should_reuse(url, stored(url, skipped=True), NOW, WEEK)
    assert not should_reuse(url, stored(url, sha=None), NOW, WEEK)
    assert not should_reuse(url, stored(url, status=503), NOW, WEEK)
    assert not should_reuse(url, stored(url, status=304), NOW, WEEK)
    assert not should_reuse(url, stored(url, status=301), NOW, WEEK)
    assert should_reuse(url, stored(url, status=404), NOW, WEEK)  # still missing


def test_replay_headers_drop_transport_headers():
    headers = {"Content-Type": "text/css", "content-encoding": "gzip",
               "content-length": "10", "set-cookie": "a=b",
               "transfer-encoding": "chunked", "cache-control": "max-age=60",
               "content-security-policy": "default-src 'self'",
               "Content-Range": "bytes 0-9/100", "Accept-Ranges": "bytes",
               "Connection": "close", "Alt-Svc": "h3=\":443\"",
               "X-Frame-Options": "DENY", "Cross-Origin-Resource-Policy": "same-origin"}
    assert replay_headers(headers) == {"content-type": "text/css",
                                       "cache-control": "max-age=60"}


def test_a_refused_file_is_never_reused():
    # a stored "429 Too Many Requests" is the server's refusal, not the file
    url = "https://e.com/assets/js/main.a1b2c3d4.js"
    assert not should_reuse(url, stored(url, status=429), NOW, WEEK)


def test_replay_headers_accepts_pairs_and_filters_the_same_way():
    stored = [["Content-Type", "text/css"], ["Content-Encoding", "gzip"],
              ["Link", "<a>"], ["Link", "<b>"]]
    assert replay_headers(stored) == {"content-type": "text/css", "link": "<a>, <b>"}
    assert replay_headers(replay_headers(stored)) == replay_headers(stored)
