import json
import re

import pytest

from sitepdf.profiles import PROFILES, detect_profile
from sitepdf.profiles.mediawiki import GROUP_OVER, MEDIAWIKI, article_url
from sitepdf.urls import Scope

START = "https://eu4.paradoxwikis.com/Europa_Universalis_4_Wiki"
PAGE = """<html><head><meta name="generator" content="MediaWiki 1.39.4">
<script>RLCONF={"wgSiteName":"Europa Universalis 4 Wiki","wgArticlePath":"/$1"};</script>
</head><body><div id="content"><h1 id="firstHeading">Europa Universalis 4 Wiki</h1></div>
{list}</body></html>"""


def with_list(titles, main="Europa Universalis 4 Wiki", path="/$1",
              server="https://eu4.paradoxwikis.com"):
    data = json.dumps({"server": server, "articlePath": path, "mainPage": main,
                       "titles": titles})
    return PAGE.replace("{list}", f'<script type="text/plain" id="sitepdf-mediawiki">{data}</script>')


def test_detected_from_generator():
    assert detect_profile(PAGE) is MEDIAWIKI
    assert PROFILES["mediawiki"] is MEDIAWIKI


def test_article_urls_follow_mediawiki_encoding():
    base = "https://eu4.paradoxwikis.com"
    assert article_url(base, "/$1", "Abu Bakr II’s Ambition") == \
        "https://eu4.paradoxwikis.com/Abu_Bakr_II%E2%80%99s_Ambition"
    assert article_url(base, "/wiki/$1", "Patch 1.30: Fixes (beta)") == \
        "https://eu4.paradoxwikis.com/wiki/Patch_1.30:_Fixes_(beta)"
    assert article_url(base, "/$1", "AT&T 50% off?") == \
        "https://eu4.paradoxwikis.com/AT%26T_50%25_off%3F"


def test_small_wiki_lists_the_main_page_then_articles_in_order():
    nodes = MEDIAWIKI.parse_sidebar(with_list(["Aachen", "Absolutism",
                                               "Europa Universalis 4 Wiki"]), START)
    assert [(n.title, n.url) for n in nodes] == [
        ("Europa Universalis 4 Wiki", START),
        ("Aachen", "https://eu4.paradoxwikis.com/Aachen"),
        ("Absolutism", "https://eu4.paradoxwikis.com/Absolutism"),
    ]


def test_large_wiki_groups_articles_by_first_letter():
    titles = [f"Alpha {i}" for i in range(GROUP_OVER)] + ["beta", "Ölberg", "1444"]
    nodes = MEDIAWIKI.parse_sidebar(with_list(titles), START)
    assert nodes[0].title == "Europa Universalis 4 Wiki"
    groups = {n.title: n for n in nodes[1:]}
    assert list(groups) == ["#", "A", "B", "Ö"]
    assert all(g.url is None for g in groups.values())
    assert len(groups["A"].children) == GROUP_OVER
    assert [c.title for c in groups["#"].children] == ["1444"]
    assert [c.title for c in groups["B"].children] == ["beta"]


def test_page_without_the_list_gives_no_nodes():
    assert MEDIAWIKI.parse_sidebar(PAGE, START) == []


def test_default_excludes_keep_the_crawl_on_articles():
    excludes = MEDIAWIKI.default_excludes(START, PAGE, "/")
    scope = Scope("eu4.paradoxwikis.com", "/", excludes=tuple(excludes))
    for url in ("https://eu4.paradoxwikis.com/Aachen",
                "https://eu4.paradoxwikis.com/Patch_1.30:_Fixes",
                "https://eu4.paradoxwikis.com/Talking_heads"):
        assert scope.allows(url), url
    for url in ("https://eu4.paradoxwikis.com/index.php?title=Aachen&action=edit",
                "https://eu4.paradoxwikis.com/Aachen?action=history",
                "https://eu4.paradoxwikis.com/Aachen?oldid=1234",
                "https://eu4.paradoxwikis.com/Aachen?diff=5&oldid=4",
                "https://eu4.paradoxwikis.com/Special:AllPages",
                "https://eu4.paradoxwikis.com/Special%3ARandom",
                "https://eu4.paradoxwikis.com/Talk:Aachen",
                "https://eu4.paradoxwikis.com/User:Someone",
                "https://eu4.paradoxwikis.com/User_talk:Someone",
                "https://eu4.paradoxwikis.com/File:Map.png",
                "https://eu4.paradoxwikis.com/Category:Provinces",
                "https://eu4.paradoxwikis.com/Template:Infobox",
                "https://eu4.paradoxwikis.com/Europa_Universalis_4_Wiki:About",
                "https://eu4.paradoxwikis.com/api.php?action=query"):
        assert not scope.allows(url), url


def test_expand_script_asks_the_api_for_articles_only():
    js = MEDIAWIKI.expand_js
    for part in ("api.php", "list=allpages", "apnamespace=0",
                 "apfilterredir=nonredirects", "apcontinue", "sitepdf-mediawiki",
                 "maxlag=5", "Retry-After"):
        assert part in js, part


def test_print_settings():
    assert MEDIAWIKI.content_selector == "#content"
    assert MEDIAWIKI.static_content is True
    for part in ("#mw-navigation", "#mw-panel", ".mw-editsection", "#footer", "#siteNotice",
                 ".firstHeading::before"):
        assert part in MEDIAWIKI.hide_css, part


def test_project_namespace_found_from_the_opensearch_link():
    # some wikis load wgSiteName from a script; the OpenSearch link always names the site
    html = ('<html><head><link rel="search" type="application/opensearchdescription+xml" '
            'href="/opensearch_desc.php" title="Europa Universalis 4 Wiki (en)"/></head></html>')
    excludes = MEDIAWIKI.default_excludes(START, html, "/")
    scope = Scope("eu4.paradoxwikis.com", "/", excludes=tuple(excludes))
    assert not scope.allows("https://eu4.paradoxwikis.com/Europa_Universalis_4_Wiki:Style")
    assert scope.allows("https://eu4.paradoxwikis.com/Europa_Universalis_4_Wiki")
