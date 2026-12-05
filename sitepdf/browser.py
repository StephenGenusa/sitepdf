"""Browser steps shared by capture and printing."""
import time

# Load lazy images, then wait for them (max 5s each). First force eager
# loading and copy data-src style attributes into src, so images that only
# load when a script sees them scrolled into view start loading at once. Then
# scroll down in steps of 75% of the window, so each part of the page is seen
# at least once, pausing 250 ms at each stop and 20 s in all.
SCROLL_JS = """
async () => {
  document.querySelectorAll('img[loading="lazy"], iframe[loading="lazy"]')
    .forEach(el => { el.loading = 'eager'; });
  const pairs = [['data-src', 'src'], ['data-lazy-src', 'src'],
                 ['data-original', 'src'], ['data-lazy', 'src'],
                 ['data-srcset', 'srcset']];
  document.querySelectorAll('img').forEach(img => {
    for (const [from, to] of pairs) {   
      if (img.hasAttribute(from) && !img.getAttribute(to)) {
        img.setAttribute(to, img.getAttribute(from));
      }
    }
  });
  document.querySelectorAll('picture source[data-srcset]').forEach(source => {
    if (!source.getAttribute('srcset')) {
      source.setAttribute('srcset', source.getAttribute('data-srcset'));
    }
  });
  const step = Math.max(150, Math.floor(window.innerHeight * 0.75));
  const until = Date.now() + 30000;
  for (let y = step; y < document.documentElement.scrollHeight && Date.now() < until;
       y += step) {
    window.scrollTo(0, y);
    await new Promise(r => setTimeout(r, 250));
  }
  window.scrollTo(0, 0);
  await Promise.all(Array.from(document.images).filter(i => !i.complete).map(
    i => new Promise(r => {
      i.addEventListener('load', r, {once: true});
      i.addEventListener('error', r, {once: true});
      setTimeout(r, 5000);
    })));
}
"""


def wait_for_quiet(page, idle_ms: int) -> None:
    """Wait for the network to go quiet, but never longer than idle_ms."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    try:
        page.wait_for_load_state("networkidle", timeout=idle_ms)
    except PlaywrightTimeout:
        pass  # some sites never go quiet; "load" is enough


def settle(page, url: str, limit_ms: int = 15_000) -> None:
    """Load url and wait until its address and title stop changing, at most limit_ms.

    A script bot check sets a cookie and reloads; this lets it finish.
    """
    page.goto(url, wait_until="load", timeout=60_000)
    deadline = time.monotonic() + limit_ms / 1000
    last = None
    while time.monotonic() < deadline:
        wait_for_quiet(page, 3000)
        page.wait_for_timeout(1000)
        try:
            now = (page.url, page.title())
        except Exception:
            now = None  # the page is reloading
        if now is not None and now == last:
            break
        last = now


def open_browser(p, *, plain_headers: bool = False):
    """Start Chromium without a window; return (browser, options for new_context).

    Chromium without a window names itself "HeadlessChrome" in its User-Agent
    and sec-ch-ua headers, and some sites refuse it, e.g. Wikipedia answers
    429. plain_headers starts the full browser instead of the headless shell,
    which drops the name from sec-ch-ua, and gives every context the
    User-Agent the same browser sends with a window.
    """
    if not plain_headers:
        return p.chromium.launch(), {}
    browser = p.chromium.launch(channel="chromium")
    page = browser.new_page()
    try:
        agent = page.evaluate("navigator.userAgent")
    finally:
        page.close()
    return browser, {"user_agent": agent.replace("HeadlessChrome", "Chrome")}
