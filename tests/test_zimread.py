import pytest

from sitepdf.zimread import Addresses, BadZim, canonical_base, open_zim
from tests.zim_fixture import article, write_zim

NAMES = ["Amateur_radio", "AC/DC", "Yagi–Uda_antenna", "Mercury_(planet)",
         "What_Is_Life?", "100%", "C#", "A B"]


@pytest.fixture
def tiny(tmp_path):
    return write_zim(tmp_path / "tiny.zim", [
        article("Amateur_radio", "Amateur radio", "A hobby.", links=["Morse_code"]),
        article("Morse_code", "Morse code", "Dots and dashes used in amateur radio."),
        ("_mw_/site.css", "", "text/css", "body{color:red}"),
    ], redirects=[("Ham_radio", "Ham radio", "Amateur_radio")], main="Amateur_radio")


def test_metadata_and_date(tiny):
    with open_zim(tiny) as zim:
        assert (zim.name, zim.scraper, zim.source) == ("tiny.zim", "mwoffliner 2.0.0",
                                                       "en.wikipedia.org")
        assert zim.date.startswith("2026-08-25")
        assert zim.metadata("Nope") is None


def test_entries_follow_redirects(tiny):
    with open_zim(tiny) as zim:
        assert zim.has("Ham_radio") and zim.is_redirect("Ham_radio")
        assert not zim.is_redirect("Amateur_radio") and not zim.is_redirect("Missing")
        assert zim.resolve("Ham_radio") == "Amateur_radio"
        assert zim.entry("Ham_radio").path == "Amateur_radio"
        assert zim.entry("Ham_radio").title == "Amateur radio"
        assert zim.entry("_mw_/site.css").mimetype == "text/css"
        assert zim.resolve("Missing") is None and zim.entry("Missing") is None
        assert zim.text("Missing") == ""


def test_read_respects_the_size_limit(tiny):
    with open_zim(tiny) as zim:
        assert zim.read("_mw_/site.css") == b"body{color:red}"
        assert zim.read("_mw_/site.css", max_size=4) is None
        assert zim.read("Missing") is None


def test_search_and_suggest_return_paths(tiny):
    with open_zim(tiny) as zim:
        assert set(zim.search("amateur radio", 10)) == {"Amateur_radio", "Morse_code"}
        assert zim.suggest("ham") == ["Ham_radio"]
        assert zim.search("zzzz", 10) == []


@pytest.mark.parametrize("name", NAMES)
def test_address_and_path_round_trip(name):
    a = Addresses("https://en.wikipedia.org/wiki/")
    url = a.address(name)
    assert url.startswith("https://en.wikipedia.org/wiki/")
    assert "?" not in url and "#" not in url and " " not in url
    assert a.path(url) == name


def test_path_is_none_off_the_base():
    a = Addresses("https://en.wikipedia.org/wiki/")
    assert a.path("https://en.wikipedia.org/w/index.php") is None
    assert a.path("https://example.com/wiki/A") is None


def test_base_comes_from_the_canonical_link(tiny, tmp_path):
    with open_zim(tiny) as zim:
        assert zim.addresses("Amateur_radio").base == "https://en.wikipedia.org/wiki/"
    assert canonical_base('<link rel="canonical" href="https://x.org/w/A/B">', "A/B") \
        == "https://x.org/w/"
    assert canonical_base("<p>none</p>", "A") is None
    bare = write_zim(tmp_path / "bare.zim", [("A", "A", "text/html", "<p>a</p>")],
                     metadata={"Source": "wiki.example.org"})
    with open_zim(bare) as zim:
        assert zim.addresses("A").base == "https://wiki.example.org/"


def test_a_file_that_is_not_a_zim_is_refused(tmp_path):
    (tmp_path / "x.zim").write_bytes(b"not a zim")
    with pytest.raises(BadZim):
        with open_zim(tmp_path / "x.zim"):
            pass


# --- the record stream for a page list

from sitepdf.zimread import ZimStats, css_references, needed_files, records  # noqa: E402
from tests.zim_fixture import PNG  # noqa: E402

W = "https://en.wikipedia.org/wiki/"


@pytest.fixture
def shelf(tmp_path):
    css = ('@import "more.css"; body{background:url(../_assets_/x/bg.png)} '
           '@font-face{src:url(data:font/woff2;base64,AAAA)}')
    return write_zim(tmp_path / "shelf.zim", [
        article("A", "Alpha", 'one <img srcset="./_assets_/x/a.webp 1x, ./_assets_/x/two.webp 2x">',
                links=["B", "Bee", "C"],
                images=["_assets_/x/a.webp", "_assets_/x/gone.webp"]),
        article("B", "Beta", "two", images=["_assets_/x/a.webp", "_assets_/x/big.png"]),
        article("C", "Gamma", "three"),
        ("_mw_/site.css", "", "text/css", css),
        ("_mw_/more.css", "", "text/css", "p{margin:0}"),
        ("_assets_/x/a.webp", "", "image/webp", b"RIFFaaaa"),
        ("_assets_/x/two.webp", "", "image/webp", b"RIFFtwo"),
        ("_assets_/x/bg.png", "", "image/png", PNG),
        ("_assets_/x/big.png", "", "image/png", PNG + b"\0" * 5000),
    ], redirects=[("Bee", "Bee", "B"), ("Cee", "Cee", "C")], main="A")


def run(zim_path, pages, max_size=4000):
    kept, stats = {}, ZimStats()
    with open_zim(zim_path) as zim:
        out = list(records(zim, zim.addresses("A"), pages, max_size=max_size, stats=stats,
                           remember=lambda sha, body, kind: kept.__setitem__(sha, body)))
    return out, stats, kept


def test_pages_and_the_files_they_need_come_out_once(shelf):
    out, stats, kept = run(shelf, ["A", "B"])
    urls = [r.url for r in out]
    assert len(urls) == len(set(urls))
    assert {W + "A", W + "B", W + "_mw_/site.css", W + "_mw_/more.css",
            W + "_assets_/x/a.webp", W + "_assets_/x/bg.png",
            W + "_assets_/x/two.webp"} <= set(urls)
    assert W + "C" not in urls                 # linked, but not listed


def test_records_look_like_web_answers(shelf):
    out, _, kept = run(shelf, ["A"])
    page = next(r for r in out if r.url == W + "A")
    assert page.status == 200 and page.date.startswith("2026-08-25")
    assert dict(page.headers)["Content-Type"] == "text/html; charset=utf-8"
    assert page.sha256 and kept[page.sha256] == page.body
    image = next(r for r in out if r.url.endswith("a.webp"))
    assert dict(image.headers)["Content-Type"] == "image/webp"


def test_missing_and_oversized_files_are_counted(shelf):
    out, stats, _ = run(shelf, ["A", "B"])
    assert stats.missing == [W + "_assets_/x/gone.webp"]
    assert stats.too_large == [W + "_assets_/x/big.png"]
    assert not any(r.url.endswith(("gone.webp", "big.png")) for r in out)


def test_a_linked_redirect_to_an_included_page_becomes_a_redirect_record(shelf):
    out, _, _ = run(shelf, ["A", "B"])
    hop = next(r for r in out if r.url == W + "Bee")
    assert hop.status == 301 and dict(hop.headers)["Location"] == W + "B"
    assert hop.body is None and hop.sha256 is None
    assert not any(r.url == W + "Cee" for r in out)     # its target is not included


def test_a_listed_redirect_gives_the_redirect_and_its_target(shelf):
    out, _, _ = run(shelf, ["Cee"])
    assert {r.url: r.status for r in out if r.url in (W + "Cee", W + "C")} \
        == {W + "Cee": 301, W + "C": 200}


def test_a_listed_page_that_is_absent_is_reported(shelf):
    out, stats, _ = run(shelf, ["A", "Nope"])
    assert W + "Nope" in stats.missing


def test_data_and_outside_references_are_ignored():
    assert css_references('a{b:url(data:x)} c{d:url("//cdn/x.png")} e{f:url(g.png)}') == ["g.png"]
    assert needed_files('<img src="./a.png"><script src="https://x/y.js"></script>'
                        '<link rel="stylesheet" href="s.css"><a href="B">b</a>') \
        == ["./a.png", "s.css"]


def test_entries_under_a_folder_are_listed(shelf):
    with open_zim(shelf) as zim:
        assert list(zim.under("_mw_/")) == ["_mw_/more.css", "_mw_/site.css"]
        assert list(zim.under("_assets_/x/"))[:2] == ["_assets_/x/a.webp", "_assets_/x/bg.png"]
        assert list(zim.under("Nothing/")) == []
        assert list(zim.under("B")) == ["B", "Bee"]


def test_scripts_a_loader_fetches_by_name_come_with_it(tmp_path):
    # a wiki page names one loader script; the loader asks for the others by name at print time
    page = article("A", "Alpha", '<script src="./_mw_/startup.js"></script>')
    source = write_zim(tmp_path / "js.zim", [
        page,
        ("_mw_/startup.js", "", "text/javascript", "load()"),
        ("_mw_/jquery.js", "", "application/javascript", "jq()"),
        ("_mw_/site.js", "", "text/javascript", "site()"),
        ("_mw_/site.css", "", "text/css", "a{}"),
        ("_mw_/unused.css", "", "text/css", "b{}"),
        ("_res_/other.js", "", "text/javascript", "no()"),
    ], main="A")
    out, stats, _ = run(source, ["A"])
    urls = {r.url for r in out}
    assert {W + "_mw_/startup.js", W + "_mw_/jquery.js", W + "_mw_/site.js"} <= urls
    assert W + "_mw_/unused.css" not in urls and W + "_res_/other.js" not in urls
    assert stats.missing == []


@pytest.mark.parametrize("base", ["https://evil.example/wiki/", "http://127.0.0.1:8080/x/",
                                  "file:///etc/", "javascript:alert(1)//"])
def test_a_canonical_link_off_the_zims_own_site_is_not_believed(tmp_path, base):
    source = write_zim(tmp_path / "c.zim", [article("A", "A", "x", base=base)])
    with open_zim(source) as zim:
        assert zim.addresses("A").base == "https://en.wikipedia.org/"


def test_without_a_source_only_a_web_address_is_a_base(tmp_path):
    ok = write_zim(tmp_path / "ok.zim", [article("A", "A", "x", base="https://w.example/wiki/")],
                   metadata={"Source": ""})
    with open_zim(ok) as zim:
        assert zim.addresses("A").base == "https://w.example/wiki/"
    bad = write_zim(tmp_path / "bad.zim", [article("A", "A", "x", base="file:///etc/")],
                    metadata={"Source": ""})
    with open_zim(bad) as zim, pytest.raises(BadZim):
        zim.addresses("A")


def test_a_source_given_as_an_address_is_read_as_its_host(tmp_path):
    source = write_zim(tmp_path / "s.zim", [article("A", "A", "x")],
                       metadata={"Source": "https://en.wikipedia.org/"})
    with open_zim(source) as zim:
        assert zim.addresses("A").base == "https://en.wikipedia.org/wiki/"


# --- kinds of ZIM

from tests.zim_fixture import crawl_page, crawl_zim  # noqa: E402


def test_a_zimit_file_is_crawl_kind(tmp_path):
    z = crawl_zim(tmp_path / "c.zim", [crawl_page("e.com/", "Home", "<p>hi</p>")],
                  main="e.com/")
    with open_zim(z) as zim:
        assert (zim.kind, zim.known_scraper, zim.main) == ("crawl", True, "e.com/")
        assert set(zim.paths()) >= {"e.com/", "_zim_static/wombatSetup.js", "mainPage"}


def test_mwoffliner_and_unknown_scrapers_are_wiki_kind(tiny, tmp_path):
    with open_zim(tiny) as zim:
        assert (zim.kind, zim.known_scraper, zim.main) == ("wiki", True, "Amateur_radio")
    other = write_zim(tmp_path / "o.zim", [("A", "A", "text/html", "<p>a</p>")],
                      metadata={"Scraper": "sotoki 3.0"})
    with open_zim(other) as zim:
        assert (zim.kind, zim.known_scraper, zim.main) == ("wiki", False, None)


def test_an_old_layout_zimit_file_is_refused(tmp_path):
    z = crawl_zim(tmp_path / "old.zim", [crawl_page("e.com/", "Home", "x")],
                  main="e.com/", helpers=False, scraper="warc2zim 1.5.5,zimit 1.6.3")
    with pytest.raises(BadZim, match="zimit 1.6.3"):
        with open_zim(z):
            pass


# --- a whole ZIM: its pages, their count, and all of it as records

from sitepdf.zimread import count_pages, scheme_of, whole_pages, whole_records  # noqa: E402
from tests.zim_fixture import category, site_entries  # noqa: E402

E = "https://e.com/"


@pytest.fixture
def site(tmp_path):
    entries, redirects = site_entries()
    return crawl_zim(tmp_path / "site.zim", entries, redirects=redirects, main="e.com/")


def test_crawl_pages_are_the_start_hosts_html_in_link_order(site):
    with open_zim(site) as zim:
        pages = whole_pages(zim)
    assert [p.url for p in pages] == [E, E + "b", E + "a", E + "c", E + "orphan"]
    assert pages[0].title == "Home" and pages[3].title is None
    assert not any("btn.e.org" in p.url for p in pages)


def test_count_pages_stops_early(site):
    with open_zim(site) as zim:
        assert count_pages(zim, 100) == 5
        assert count_pages(zim, 2) == 3


def test_crawl_records_carry_real_addresses(site):
    kept, stats = {}, ZimStats()
    with open_zim(site) as zim:
        out = {r.url: r for r in whole_records(
            zim, max_size=10**6, stats=stats,
            remember=lambda sha, body, kind: kept.__setitem__(sha, body))}
    assert set(out) == {E, E + "a", E + "b", E + "c", E + "orphan", E + "site.css",
                        "https://cdn.e.org/bg.png", "https://btn.e.org/w.html",
                        E + "api?x=1", E + "old"}
    home = out[E].body.decode()
    assert "WB Insert" not in home and 'href="https://e.com/b"' in home
    assert 'src="https://btn.e.org/w.html"' in home
    assert b"url(https://cdn.e.org/bg.png)" in out[E + "site.css"].body
    assert out[E + "old"].status == 301
    assert dict(out[E + "old"].headers)["Location"] == E + "a"
    assert kept[out[E].sha256] == out[E].body          # the stored body is the restored one
    assert out["https://cdn.e.org/bg.png"].body == PNG


def test_an_http_site_keeps_its_scheme(tmp_path):
    z = crawl_zim(tmp_path / "h.zim", [
        crawl_page("e.com/", "Home", '<a href="a">a</a>', scheme="http"),
        crawl_page("e.com/a", "A", "x", scheme="http", insert=False),
        ("e.com/s.css", "", "text/css", "a{}")], main="e.com/")
    with open_zim(z) as zim:
        assert scheme_of(zim) == "http"
        urls = [r.url for r in whole_records(zim, max_size=10**6, stats=ZimStats(),
                                             remember=lambda *a: None)]
        assert [p.url for p in whole_pages(zim)] == ["http://e.com/", "http://e.com/a"]
    assert set(urls) == {"http://e.com/", "http://e.com/a", "http://e.com/s.css"}


def test_a_start_page_with_no_block_means_https(tmp_path):
    z = crawl_zim(tmp_path / "n.zim", [crawl_page("e.com/", "Home", "x", insert=False)],
                  main="e.com/")
    with open_zim(z) as zim:
        assert scheme_of(zim) == "https" and whole_pages(zim)[0].url == "https://e.com/"


def test_wiki_pages_are_articles_start_first_then_by_title(tmp_path):
    z = write_zim(tmp_path / "w.zim", [
        article("Zebra", "Zebra"), article("Apple", "apple"), article("Main_Page", "Main"),
        category("Things", members=["Apple"]), ("_mw_/site.css", "", "text/css", "a{}")],
        redirects=[("Zed", "Zed", "Zebra")], main="Main_Page")
    with open_zim(z) as zim:
        assert [p.url for p in whole_pages(zim)] == [W + "Main_Page", W + "Apple", W + "Zebra"]
        assert count_pages(zim, 100) == 3
        out = {r.url: r for r in whole_records(zim, max_size=10**6, stats=ZimStats(),
                                               remember=lambda *a: None)}
    assert {W + "Category:Things", W + "_mw_/site.css", W + "Zed"} <= set(out)
    assert out[W + "Zed"].status == 301 and dict(out[W + "Zed"].headers)["Location"] == W + "Zebra"


def test_oversized_entries_are_counted_not_read(site):
    stats = ZimStats()
    with open_zim(site) as zim:
        out = list(whole_records(zim, max_size=10, stats=stats, remember=lambda *a: None))
    assert "https://cdn.e.org/bg.png" in stats.too_large
    assert not any(r.url == "https://cdn.e.org/bg.png" for r in out)


# --- nothing reads more of an entry than the size limit allows

def test_text_is_empty_for_an_entry_over_the_limit(tiny):
    with open_zim(tiny) as zim:
        assert zim.text("Amateur_radio") != ""
        assert zim.text("Amateur_radio", max_size=10) == ""


def test_page_lists_do_not_read_pages_over_the_limit(site, monkeypatch):
    with open_zim(site) as zim:
        read = []
        real = zim.read
        monkeypatch.setattr(zim, "read", lambda path, max_size=None: (
            read.append((path, max_size)), real(path, max_size))[1])
        pages = whole_pages(zim, max_size=50)
        assert all(limit is not None and limit <= 50 for _, limit in read)
        # no page could be read, so nothing is ordered by links: all five, by path
        assert [p.url for p in pages] == [E, E + "a", E + "b", E + "c", E + "orphan"]
        read.clear()
        list(whole_records(zim, max_size=50, stats=ZimStats(), remember=lambda *a: None))
        assert all(limit is not None and limit <= 50 for _, limit in read)


def test_a_module_script_loses_the_import_of_the_helper(tmp_path):
    line = ('import { window, document } from "../_zim_static/__wb_module_decl.js";\n')
    z = crawl_zim(tmp_path / "m.zim", [
        crawl_page("e.com/", "Home", '<script type="module" src="app.js"></script>'),
        ("e.com/app.js", "", "text/javascript", line + "document.title = 'x';\n"),
        ("e.com/own.js", "", "application/javascript",
         'import { a } from "./lib.js";\nconsole.log(a);\n')], main="e.com/")
    with open_zim(z) as zim:
        out = {r.url: r.body for r in whole_records(zim, max_size=10**6, stats=ZimStats(),
                                                    remember=lambda *a: None)}
    assert out["https://e.com/app.js"] == b"document.title = 'x';\n"
    assert out["https://e.com/own.js"].startswith(b'import { a } from "./lib.js";')


# --- findings of the branch review

def test_a_malformed_link_or_block_does_not_stop_the_import(tmp_path):
    from tests.zim_fixture import wb_insert
    bad_block = wb_insert("https://e.com/", 0).replace("https://e.com/", "https://[bad/")
    z = crawl_zim(tmp_path / "b.zim", [
        ("e.com/", "Home", "text/html",
         f'<html><head>{bad_block}</head><body><a href="http://[bad/x">x</a>'
         '<a href="a">a</a></body></html>'),
        crawl_page("e.com/a", "A", "x")], main="e.com/")
    with open_zim(z) as zim:
        assert scheme_of(zim) == "https"
        assert [p.url for p in whole_pages(zim)] == [E, E + "a"]
        assert len(list(whole_records(zim, max_size=10**6, stats=ZimStats(),
                                      remember=lambda *a: None))) == 2


def test_a_page_cannot_name_an_address_on_another_host(tmp_path):
    from tests.zim_fixture import wb_insert
    def page(path, named):
        return (path, "T", "text/html",
                f"<html><head>{wb_insert(named, path.count('/'))}</head><body>x</body></html>")
    z = crawl_zim(tmp_path / "h.zim", [
        crawl_page("e.com/", "Home", '<a href="b">b</a>'),
        page("e.com/b", "https://evil.org/zzz"),
        page("ads.org/f.html", "https://e.com/c"),
        page("e.com/d", "javascript://e.com/d")], main="e.com/")
    with open_zim(z) as zim:
        assert [p.url for p in whole_pages(zim)] == [E, E + "b", E + "d"]
        urls = [r.url for r in whole_records(zim, max_size=10**6, stats=ZimStats(),
                                             remember=lambda *a: None)]
    assert sorted(urls) == ["https://ads.org/f.html", E, E + "b", E + "d"]


def test_a_mimetype_cannot_add_a_header():
    from sitepdf.zimread import content_type
    assert content_type("image/png\r\nX-Evil: 1") == "image/png X-Evil: 1"
    assert content_type("text/css") == "text/css; charset=utf-8"


def test_counting_pages_reads_no_bodies(site, monkeypatch):
    with open_zim(site) as zim:
        monkeypatch.setattr(zim, "read", lambda *a, **k: pytest.fail("a body was read"))
        monkeypatch.setattr(zim, "text", lambda *a, **k: pytest.fail("a body was read"))
        assert count_pages(zim, 100) == 5


def test_an_old_zimit_refusal_has_no_control_characters(tmp_path):
    z = crawl_zim(tmp_path / "old.zim", [crawl_page("e.com/", "Home", "x")],
                  main="e.com/", helpers=False, scraper="zimit 1.6.3\x1b[2J\n")
    with pytest.raises(BadZim) as caught:
        with open_zim(z):
            pass
    assert "zimit 1.6.3 [2J," in str(caught.value) and "\x1b" not in str(caught.value)
