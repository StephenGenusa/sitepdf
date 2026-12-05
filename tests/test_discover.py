from sitepdf.discover import (Fetched, canonical_link, extract_links, parse_sitemap,
                              robots_sitemaps, sitemap_page_urls)

URLSET = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/docs/a</loc><lastmod>2024-01-01</lastmod></url>
  <url><loc> https://example.com/docs/b </loc></url>
</urlset>"""

INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.com/sitemap-docs.xml</loc></sitemap>
</sitemapindex>"""


class FakeGet:
    """Serves canned responses; unknown URLs return 404."""

    def __init__(self, pages: dict[str, Fetched]):
        self.pages = pages
        self.calls: list[str] = []

    def __call__(self, url: str) -> Fetched:
        self.calls.append(url)
        return self.pages.get(url, Fetched(url, 404, "text/html", "not found"))


def ok(url: str, text: str, content_type: str = "application/xml") -> Fetched:
    return Fetched(url, 200, content_type, text)


def test_parse_sitemap_urlset():
    assert parse_sitemap(URLSET) == (
        ["https://example.com/docs/a", "https://example.com/docs/b"], [])


def test_parse_sitemap_index():
    assert parse_sitemap(INDEX) == ([], ["https://example.com/sitemap-docs.xml"])


def test_parse_sitemap_broken_xml_returns_nothing():
    assert parse_sitemap("<html><body>Not found</body></html") == ([], [])
    assert parse_sitemap("") == ([], [])


def test_robots_sitemaps():
    text = "User-agent: *\nDisallow: /tmp\nSitemap: https://example.com/s1.xml\n" \
           "sitemap:https://example.com/s2.xml\n"
    assert robots_sitemaps(text) == ["https://example.com/s1.xml",
                                     "https://example.com/s2.xml"]


def test_sitemap_from_robots_follows_index_one_level():
    get = FakeGet({
        "https://example.com/robots.txt":
            ok("https://example.com/robots.txt",
               "Sitemap: https://example.com/sitemap_index.xml", "text/plain"),
        "https://example.com/sitemap_index.xml":
            ok("https://example.com/sitemap_index.xml", INDEX),
        "https://example.com/sitemap-docs.xml":
            ok("https://example.com/sitemap-docs.xml", URLSET),
    })
    urls = sitemap_page_urls("https://example.com/docs/intro", get=get)
    assert urls == ["https://example.com/docs/a", "https://example.com/docs/b"]


def test_sitemap_falls_back_to_default_path():
    get = FakeGet({
        "https://example.com/sitemap.xml": ok("https://example.com/sitemap.xml", URLSET),
    })
    urls = sitemap_page_urls("https://example.com/docs/intro", get=get)
    assert urls == ["https://example.com/docs/a", "https://example.com/docs/b"]
    assert get.calls == ["https://example.com/robots.txt",
                         "https://example.com/sitemap.xml"]


def test_sitemap_in_the_scope_folder_is_read_too():
    # the root sitemap is blocked (e.g. a Cloudflare challenge page); the docs
    # folder has its own sitemap index
    get = FakeGet({
        "https://example.com/robots.txt":
            ok("https://example.com/robots.txt", "Sitemap: https://example.com/sitemap.xml",
               "text/plain"),
        "https://example.com/sitemap.xml":
            Fetched("https://example.com/sitemap.xml", 403, "text/html",
                    "<html>Just a moment...</html>"),
        "https://example.com/docs/sitemap.xml":
            ok("https://example.com/docs/sitemap.xml", INDEX),
        "https://example.com/sitemap-docs.xml":
            ok("https://example.com/sitemap-docs.xml", URLSET),
    })
    urls = sitemap_page_urls("https://example.com/docs", get=get, scope_prefix="/docs/")
    assert urls == ["https://example.com/docs/a", "https://example.com/docs/b"]


def test_soft_404_robots_and_missing_sitemap_give_empty_list():
    get = FakeGet({
        # an HTML "not found" page served with status 200
        "https://example.com/robots.txt":
            ok("https://example.com/robots.txt", "<html>Page not found</html>",
               "text/html"),
        "https://example.com/sitemap.xml":
            ok("https://example.com/sitemap.xml", "<html>Page not found</html>",
               "text/html"),
    })
    assert sitemap_page_urls("https://example.com/docs/intro", get=get) == []


def test_sitemap_urls_are_deduplicated():
    get = FakeGet({
        "https://example.com/robots.txt":
            ok("https://example.com/robots.txt",
               "Sitemap: https://example.com/a.xml\nSitemap: https://example.com/b.xml",
               "text/plain"),
        "https://example.com/a.xml": ok("https://example.com/a.xml", URLSET),
        "https://example.com/b.xml": ok("https://example.com/b.xml", URLSET),
    })
    assert sitemap_page_urls("https://example.com/", get=get) == [
        "https://example.com/docs/a", "https://example.com/docs/b"]


def test_extract_links_resolves_and_filters():
    html = """<a href="b">B</a><a href="/docs/c#part">C</a><a href="#top">T</a>
              <a href="mailto:x@y.z">M</a><a href="javascript:void(0)">J</a>
              <a href="b">B again</a><a>no href</a>"""
    assert extract_links(html, "https://example.com/docs/a") == [
        "https://example.com/docs/b", "https://example.com/docs/c"]


def test_extract_links_keeps_urls_as_written_without_fragment():
    html = ('<a href="/docs/a/index.html#x">A</a><a href="/docs/a/index.html">A2</a>'
            '<a href="/docs/b/?utm_source=z">B</a>')
    assert extract_links(html, "https://example.com/docs/") == [
        "https://example.com/docs/a/index.html", "https://example.com/docs/b/?utm_source=z"]


def test_extract_links_skips_malformed_and_mixed_case_schemes():
    html = '<a href="http://[bad">x</a><a href="JavaScript:x">y</a><a href="MAILTO:a@b.c">z</a><a href="ok">ok</a>'
    assert extract_links(html, "https://example.com/docs/a") == ["https://example.com/docs/ok"]


def test_canonical_link_resolves_against_the_page():
    html = '<html><head><link rel="canonical" href="/docs/hub/jobs"></head></html>'
    assert canonical_link(html, "https://hf.co/docs/hub/en/jobs") ==         "https://hf.co/docs/hub/jobs"


def test_canonical_link_accepts_several_rel_values_and_any_case():
    html = '<link REL="Canonical alternate" href="https://e.com/a">'
    assert canonical_link(html, "https://e.com/b") == "https://e.com/a"


def test_no_canonical_link_gives_none():
    assert canonical_link("<html><head></head></html>", "https://e.com/a") is None
    assert canonical_link('<link rel="canonical" href="  ">', "https://e.com/a") is None
