"""The MediaWiki page list comes from the API even before the wiki's own scripts run."""
import json

import pytest
from playwright.sync_api import sync_playwright

from sitepdf.profiles.mediawiki import MEDIAWIKI

pytestmark = pytest.mark.integration

# no window.mw: the wiki's scripts have not run yet
PAGE = """<html><head><meta name="generator" content="MediaWiki 1.39.4">
<link rel="EditURI" type="application/rsd+xml" href="https://wiki.example/w/api.php?action=rsd">
</head><body><div id="content"><h1 id="firstHeading">Main</h1></div></body></html>"""


def api(url: str) -> dict:
    if "apcontinue" not in url:
        return {"continue": {"apcontinue": "Beta"},
                "query": {"general": {"mainpage": "Main", "articlepath": "/$1"},
                          "allpages": [{"title": "Alpha"}, {"title": "Main"}]}}
    return {"query": {"allpages": [{"title": "Beta"}]}}


def test_list_uses_the_edit_uri_api_and_its_article_path():
    asked = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()

        def handle(route, request):
            if "/w/api.php" in request.url:
                asked.append(request.url)
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(api(request.url)))
            else:
                route.fulfill(status=200, content_type="text/html", body=PAGE)

        page.route("**/*", handle)
        page.goto("https://wiki.example/Main")
        page.evaluate(MEDIAWIKI.expand_js)
        nodes = MEDIAWIKI.parse_sidebar(page.content(), "https://wiki.example/Main")
        browser.close()
    assert len(asked) == 2
    assert [(n.title, n.url) for n in nodes] == [
        ("Main", "https://wiki.example/Main"),
        ("Alpha", "https://wiki.example/Alpha"),
        ("Beta", "https://wiki.example/Beta"),
    ]


def test_api_calls_are_paced_send_maxlag_and_wait_when_told():
    import time
    asked = []  # (seconds, url)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()

        def handle(route, request):
            if "/w/api.php" not in request.url:
                route.fulfill(status=200, content_type="text/html", body=PAGE)
                return
            asked.append((time.monotonic(), request.url))
            if len(asked) == 1:
                # the servers are busy: MediaWiki's maxlag answer
                route.fulfill(status=200, content_type="application/json",
                              headers={"Retry-After": "2"},
                              body=json.dumps({"error": {"code": "maxlag", "lag": 7}}))
            else:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(api(request.url)))

        page.route("**/*", handle)
        page.goto("https://wiki.example/Main")
        page.evaluate(MEDIAWIKI.expand_js)
        nodes = MEDIAWIKI.parse_sidebar(page.content(), "https://wiki.example/Main")
        browser.close()
    assert [n.title for n in nodes] == ["Main", "Alpha", "Beta"]
    assert len(asked) == 3  # the maxlag answer, then the two pages of titles
    assert all("maxlag=5" in url for _, url in asked)
    gaps = [b - a for (a, _), (b, _) in zip(asked, asked[1:])]
    assert gaps[0] >= 1.9  # waited as long as Retry-After said
    assert gaps[1] >= 0.9  # and about a second between ordinary requests
