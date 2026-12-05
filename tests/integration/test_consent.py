"""Cookie consent notices are clicked away before printing; other popups are left alone.

Each fixture page is served from memory, with no network.
"""
import time

import pytest
from playwright.sync_api import sync_playwright

from sitepdf.consent import dismiss_consent

pytestmark = pytest.mark.integration

ARTICLE = "<main><h1>Docs</h1>" + "<p>Text of the page.</p>" * 200 + "</main>"

ONETRUST_LIKE = ARTICLE + """
<style>html.locked, html.locked body { overflow: hidden; }</style>
<div id="onetrust-consent-sdk">
  <div class="onetrust-pc-dark-filter" style="position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:9"></div>
  <div id="onetrust-banner-sdk" role="dialog" aria-label="Cookie banner"
       style="position:fixed;bottom:0;left:0;right:0;z-index:10;background:#fff">
    <p>We use cookies to improve your experience. <a href="/privacy">Privacy policy</a></p>
    <button id="onetrust-pc-btn-handler">Cookie Settings</button>
    <button id="onetrust-reject-all-handler">Reject All</button>
    <button id="onetrust-accept-btn-handler">Accept All Cookies</button>
  </div>
</div>
<script>
  document.documentElement.classList.add('locked');
  window.choice = null;
  const close = c => () => { window.choice = c;
    document.getElementById('onetrust-consent-sdk').remove();
    document.documentElement.classList.remove('locked'); };
  document.getElementById('onetrust-reject-all-handler').onclick = close('reject');
  document.getElementById('onetrust-accept-btn-handler').onclick = close('accept');
</script>"""

SHADOW = ARTICLE + """
<div id="usercentrics-root"></div>
<script>
  window.choice = null;
  const root = document.getElementById('usercentrics-root').attachShadow({mode: 'open'});
  root.innerHTML = `<div style="position:fixed;bottom:0;left:0;right:0;background:#eee">
     <p>Wir verwenden Cookies und ähnliche Technologien.</p>
     <button id="acc">Alle akzeptieren</button><button id="den">Alle ablehnen</button></div>`;
  root.getElementById('den').onclick = () => { window.choice = 'reject'; root.innerHTML = ''; };
  root.getElementById('acc').onclick = () => { window.choice = 'accept'; root.innerHTML = ''; };
</script>"""

IFRAME_PARENT = ARTICLE + """
<div id="sp_message_container" style="position:fixed;inset:0;z-index:10">
  <iframe src="https://cmp.example/msg" style="width:100%;height:100%;border:0"></iframe>
</div>
<script>
  window.choice = null;
  addEventListener('message', e => { window.choice = e.data;
    document.getElementById('sp_message_container').remove(); });
</script>"""

IFRAME_CHILD = """<body><p>We and our partners store and/or access information on a device,
such as cookies.</p><button onclick="parent.postMessage('accept','*')">Accept</button>
<button onclick="parent.postMessage('reject','*')">Reject all</button></body>"""

NEWSLETTER = ARTICLE + """
<div role="dialog" aria-modal="true" style="position:fixed;top:20%;left:20%;width:60%;background:#fff">
  <p>Subscribe to our newsletter! We respect your privacy and never share cookies of your data.</p>
  <input type="email" placeholder="you@example.com"><button id="ok">OK</button>
  <a href="/signup">Accept</a>
</div>
<script>window.clicked = false; document.getElementById('ok').onclick = () => { window.clicked = true; };</script>"""

STICKY_SIDEBAR = """<div style="display:flex"><nav style="position:sticky;top:0;height:100vh;width:200px">
<a href="/cookies">Cookie policy</a><a href="/a">Accept headers</a></nav>""" + ARTICLE + "</div>"

LINK_ONLY = ARTICLE + """
<div style="position:fixed;bottom:0;left:0;right:0">This site uses cookies.
<a href="https://other.example/agree">Accept</a></div>"""

PAGES = {"onetrust": ONETRUST_LIKE, "shadow": SHADOW, "iframe": IFRAME_PARENT,
         "newsletter": NEWSLETTER, "plain": ARTICLE, "sidebar": STICKY_SIDEBAR,
         "linkonly": LINK_ONLY}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def open_page(browser):
    pages = []

    def go(name):
        page = browser.new_page(viewport={"width": 1000, "height": 700})
        page.navigations = []

        def handle(route, request):
            if request.is_navigation_request() and request.frame == page.main_frame \
                    and page.navigations is not None and len(page.navigations) > 0:
                page.navigations.append(request.url)
                route.abort()
                return
            if request.url.startswith("https://cmp.example/"):
                route.fulfill(body=IFRAME_CHILD, content_type="text/html")
            else:
                if request.frame == page.main_frame:
                    page.navigations.append(request.url)
                route.fulfill(body=f"<html><body>{PAGES[name]}</body></html>",
                              content_type="text/html")

        page.route("**/*", handle)
        page.goto(f"https://e.com/{name}")
        page.wait_for_timeout(100)
        pages.append(page)
        return page

    yield go
    for p in pages:
        p.close()


def test_onetrust_like_banner_is_rejected_and_unlocked(open_page):
    page = open_page("onetrust")
    report = dismiss_consent(page)
    assert page.evaluate("choice") == "reject"
    assert page.evaluate("getComputedStyle(document.documentElement).overflow") != "hidden"
    assert report.found and "click:reject all" in report.steps


def test_banner_in_open_shadow_root(open_page):
    page = open_page("shadow")
    dismiss_consent(page)
    assert page.evaluate("choice") == "reject"


def test_banner_in_cross_origin_iframe(open_page):
    page = open_page("iframe")
    dismiss_consent(page)
    assert page.evaluate("choice") == "reject"
    assert page.locator("#sp_message_container").count() == 0


def test_newsletter_popup_is_not_clicked(open_page):
    page = open_page("newsletter")
    report = dismiss_consent(page)
    assert page.evaluate("clicked") is False
    assert page.navigations == ["https://e.com/newsletter"]
    assert not any(s.startswith("click") for s in report.steps)


def test_page_without_banner_is_untouched(open_page):
    page = open_page("plain")
    report = dismiss_consent(page)
    assert report.found is False and report.steps == []


def test_sticky_sidebar_with_cookie_link_is_not_a_banner(open_page):
    page = open_page("sidebar")
    report = dismiss_consent(page)
    assert report.found is False
    assert page.navigations == ["https://e.com/sidebar"]


def test_banner_with_only_an_offsite_link_is_hidden_not_followed(open_page):
    page = open_page("linkonly")
    report = dismiss_consent(page)
    assert page.navigations == ["https://e.com/linkonly"]
    assert "cleanup:banner" in report.steps


def test_accept_mode_prefers_accept(open_page):
    page = open_page("onetrust")
    dismiss_consent(page, mode="accept")
    assert page.evaluate("choice") == "accept"


def test_no_banner_probe_is_fast(open_page):
    page = open_page("plain")
    start = time.perf_counter()
    for _ in range(10):
        dismiss_consent(page)
    assert (time.perf_counter() - start) / 10 < 0.1


def test_off_mode_leaves_the_banner_alone(open_page):
    page = open_page("onetrust")
    report = dismiss_consent(page, mode="off")
    assert page.evaluate("choice") is None
    assert report.found is False


def test_hide_mode_hides_without_clicking(open_page):
    page = open_page("onetrust")
    report = dismiss_consent(page, mode="hide")
    assert page.evaluate("choice") is None
    assert not any(s.startswith("click") for s in report.steps)
    assert page.locator("#onetrust-banner-sdk").is_hidden()
    assert page.evaluate("getComputedStyle(document.documentElement).overflow") != "hidden"
