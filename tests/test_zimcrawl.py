import pytest

from sitepdf.zimcrawl import (address_of, inserted_address, path_of, restore_css,
                              restore_html, restore_reference)
from tests.zim_fixture import crawl_page


def test_the_inserted_block_names_the_page():
    html = crawl_page("e.com/docs/a", "A", "x")[3]
    assert inserted_address(html) == "https://e.com/docs/a"
    assert inserted_address(crawl_page("e.com/a", "A", "x", scheme="http")[3]) == "http://e.com/a"
    assert inserted_address("<html><body>plain</body></html>") is None
    assert inserted_address('<p>"https://not.the/block"</p>') is None


@pytest.mark.parametrize("path, url", [
    ("e.com/", "https://e.com/"),
    ("e.com/docs/a", "https://e.com/docs/a"),
    ("api.e.com/r?callback=cb", "https://api.e.com/r?callback=cb"),
    ("fonts.e.com/css?family=Noto Serif|Oxygen",
     "https://fonts.e.com/css?family=Noto%20Serif%7COxygen"),
    ("e.com/a b/ü", "https://e.com/a%20b/%C3%BC"),
    ("e.com/100%/x#y", "https://e.com/100%25/x%23y"),
])
def test_address_of_and_back(path, url):
    assert address_of(path, "https") == url
    assert path_of(url) == path


@pytest.mark.parametrize("entry, reference, expected", [
    ("e.com/docs/a", "site.css", "https://e.com/docs/site.css"),
    ("e.com/docs/a", "./", "https://e.com/docs/"),
    ("e.com/docs/a", "../img/x.png", "https://e.com/img/x.png"),
    ("e.com/docs/a", "../../fonts.e.com/css%3Ffamily=A%20B", "https://fonts.e.com/css?family=A%20B"),
    ("e.com/a", "../cdn.e.com/lib.js#frag", "https://cdn.e.com/lib.js#frag"),
    ("e.com/a", "b?x=1", "https://e.com/b?x=1"),
    ("e.com/a?p=1", "b", "https://e.com/b"),
    ("e.com/a", "https://other.org/p", "https://other.org/p"),
    ("e.com/a", "//other.org/p", "//other.org/p"),
    ("e.com/a", "#top", "#top"),
    ("e.com/a", "data:image/png;base64,AAAA", "data:image/png;base64,AAAA"),
    ("e.com/a", "mailto:x@e.com", "mailto:x@e.com"),
    ("e.com/a", "javascript:void(0)", "javascript:void(0)"),
    ("e.com/a", "", ""),
])
def test_references_become_real_addresses(entry, reference, expected):
    assert restore_reference(entry, reference, "https") == expected


def test_the_scheme_is_the_one_given():
    assert restore_reference("e.com/a", "b", "http") == "http://e.com/b"


def test_html_loses_the_block_and_gets_real_addresses():
    body = ('<a href="b">b</a><img src="../../cdn.e.com/i.png" srcset="i1.png 1x, ../../cdn.e.com/i2.png 2x">'
            '<form action="go"></form><video poster="p.jpg"></video><img data-src="lazy.png">'
            '<link rel="stylesheet" href="s.css"><a href="https://out.org/">out</a>'
            "<a href='single.html'>s</a>"
            '<p style="background:url(bg.png)">x</p><style>@import "more.css"; a{b:url(\'f.woff2\')}</style>'
            '<script src="app.js"></script><p>href="untouched" in text</p>')
    out = restore_html(crawl_page("e.com/docs/a", "A", body)[3], "e.com/docs/a", "https")
    assert "WB Insert" not in out and "wombat" not in out
    for wanted in ['href="https://e.com/docs/b"', 'src="https://cdn.e.com/i.png"',
                   "https://e.com/docs/i1.png 1x", "https://cdn.e.com/i2.png 2x",
                   'action="https://e.com/docs/go"', 'poster="https://e.com/docs/p.jpg"',
                   'data-src="https://e.com/docs/lazy.png"', 'href="https://e.com/docs/s.css"',
                   'href="https://out.org/"', "href='https://e.com/docs/single.html'",
                   "url(https://e.com/docs/bg.png)",
                   '@import "https://e.com/docs/more.css"', "url('https://e.com/docs/f.woff2')",
                   'src="https://e.com/docs/app.js"', "<title>A</title>",
                   '<p>href="untouched" in text</p>']:
        assert wanted in out, wanted


def test_css_references_are_restored_and_the_rest_is_untouched():
    css = 'a{b:url(../img/x.png)} c{d:url("data:x")} @import url(../../fonts.e.com/f.css); e{f:1}'
    out = restore_css(css, "e.com/css/site.css", "https")
    assert "url(https://e.com/img/x.png)" in out and 'url("data:x")' in out
    assert "url(https://fonts.e.com/f.css)" in out and "e{f:1}" in out


# --- findings of the branch review: hostile or unusual text

import time


def quick(work, limit=1.0):
    began = time.perf_counter()
    out = work()
    assert time.perf_counter() - began < limit
    return out


@pytest.mark.parametrize("css", [
    "a{b:url(" + " " * 200_000,
    "a{b:url(x.png;}\n" * 20_000,
    "a{b:url(x.png;}" * 20_000,
    '@import "x\n' * 20_000,
    "@import " + " " * 200_000,
])
def test_hostile_css_is_read_in_linear_time(css):
    assert quick(lambda: restore_css(css, "e.com/s.css", "https")) == css


@pytest.mark.parametrize("html", [
    "<p>a <!-- b</p>\n" * 40_000,
    "<script>" * 400_000,
    "<style>" * 100_000,
    "<!-- WB Insert -->" * 40_000,
    "<a href='x " * 40_000,
])
def test_hostile_html_is_read_in_linear_time(html):
    quick(lambda: restore_html(html, "e.com/a", "https"), 3.0)
    quick(lambda: inserted_address(html))


def test_an_unclosed_comment_or_script_leaves_the_rest_alone():
    assert restore_html('<a href="b">x</a><!-- <a href="c">', "e.com/a", "https") == \
        '<a href="https://e.com/b">x</a><!-- <a href="c">'
    assert restore_html('<a href="b">x</a><script>var a = "<a href=c>"', "e.com/a", "https") \
        == '<a href="https://e.com/b">x</a><script>var a = "<a href=c>"'


def test_a_reference_from_the_site_root_is_left_alone():
    assert restore_reference("e.com/docs/a", "/media/p.jpg", "https") == "/media/p.jpg"


# --- the forms the first version left alone

def one(tag, entry="e.com/docs/a"):
    return restore_html(tag, entry, "https")


@pytest.mark.parametrize("before, after", [
    ('<img srcset="data:image/png;base64,AAA 1x, c.png 2x">',
     '<img srcset="data:image/png;base64,AAA 1x, https://e.com/docs/c.png 2x">'),
    ('<img srcset="a,b.png 1x,c.png 2x">',
     '<img srcset="https://e.com/docs/a,b.png 1x, https://e.com/docs/c.png 2x">'),
    ('<img srcset="one.png, two.png 2x">',
     '<img srcset="https://e.com/docs/one.png, https://e.com/docs/two.png 2x">'),
    ('<link imagesrcset="w.png 480w, x.png 800w">',
     '<link imagesrcset="https://e.com/docs/w.png 480w, https://e.com/docs/x.png 800w">'),
    ('<p style="background:url(&quot;../i.png&quot;)">',
     '<p style="background:url(&quot;https://e.com/i.png&quot;)">'),
    ('<a href="b?x=1&amp;y=2">', '<a href="https://e.com/docs/b?x=1&amp;y=2">'),
    ("<a href=b>", '<a href="https://e.com/docs/b">'),
    ("<img src=../i.png alt=x>", '<img src="https://e.com/i.png" alt=x>'),
    ('<a title="a > b" href="c">', '<a title="a > b" href="https://e.com/docs/c">'),
    ("""<a title=' href="zz"' href="c">""", """<a title=' href="zz"' href="https://e.com/docs/c">"""),
    ('<meta http-equiv="refresh" content="0; url=../x">',
     '<meta http-equiv="refresh" content="0; url=https://e.com/x">'),
    ('<meta http-equiv="Refresh" content="5;URL=\'next\'">',
     '<meta http-equiv="Refresh" content="5;URL=\'https://e.com/docs/next\'">'),
    ('<meta name="description" content="0; url=../x">',
     '<meta name="description" content="0; url=../x">'),
    ('<object data="movie.swf">', '<object data="https://e.com/docs/movie.swf">'),
    ('<p data="movie.swf">', '<p data="movie.swf">'),
    ('<use xlink:href="../i.svg#a">', '<use xlink:href="https://e.com/i.svg#a">'),
    ('<body background="bg.png">', '<body background="https://e.com/docs/bg.png">'),
    ('<a href="https://out.org/?a=1&amp;b=2">', '<a href="https://out.org/?a=1&amp;b=2">'),
    ('<a HREF="b" Title=x>', '<a HREF="https://e.com/docs/b" Title=x>'),
])
def test_more_reference_forms_are_restored(before, after):
    assert one(before) == after


def test_many_unclosed_quotes_in_tags_stay_quick():
    html = ('<a title="' + "x" * 3000 + " ") * 3000
    quick(lambda: restore_html(html, "e.com/a", "https"), 3.0)
    html = "<a title='" * 100_000
    quick(lambda: restore_html(html, "e.com/a", "https"), 3.0)
