"""Stack side-by-side columns that would each run past a printed page.

A wiki main page, e.g., lays out three columns with a CSS grid. On screen they
are wide; at paper width each is a narrow strip, and one page printed as 13.
Before printing, any grid, row-direction flex box or layout table inside the
page's content whose cells sit side by side, with one cell taller than a
printed page and narrower than 60% of the content, is stacked at full width.
Stacking is kept only when the content reflows into less height, so short
items (galleries, icon rows), tall fixed-width cards and data tables are left
as they are. Nothing outside the content is touched, so a docs sidebar stays put.
"""
import re

VERSION = 3  # part of the print settings key; raise it when the rule changes

LETTER = (816, 1056)  # Chromium's default PDF paper, in CSS px (96 per inch)
UNITS = {"in": 96.0, "cm": 96 / 2.54, "mm": 96 / 25.4, "pt": 96 / 72, "px": 1.0}

STACK_JS = """
({selector, height}) => {
  const root = document.querySelector(selector);
  if (!root) return 0;
  const show = c => getComputedStyle(c).display !== 'none';
  // the height that prints: Chromium shrinks a page wider than the paper to fit
  const printed = () => {
    const d = document.documentElement;
    return d.scrollHeight * Math.min(1, innerWidth / Math.max(1, d.scrollWidth));
  };
  const force = (el, prop, value) => el.style.setProperty(prop, value, 'important');
  let count = 0;
  for (let pass = 0; pass < 5; pass++) {
    const width = root.getBoundingClientRect().width;
    const long = c => {
      const r = c.getBoundingClientRect();
      return r.height > height && r.width < 0.6 * width;
    };
    let changed = false;
    for (const el of root.querySelectorAll('*')) {
      const s = getComputedStyle(el);
      let cells;
      if (s.display.includes('grid')
          || (s.display.includes('flex') && !s.flexDirection.startsWith('column'))) {
        cells = Array.from(el.children).filter(show);
      } else if (el.tagName === 'TR') {
        cells = Array.from(el.cells).filter(show);
      } else {
        continue;
      }
      if (cells.length < 2 || !cells.some(long)) continue;
      // side by side: two cells start at different left edges and overlap in height
      const rects = cells.map(c => c.getBoundingClientRect());
      const beside = rects.some((a, i) => rects.some((b, j) =>
        j > i && Math.abs(a.left - b.left) > 1 && a.top < b.bottom && b.top < a.bottom));
      if (!beside) continue;
      const box = el.tagName === 'TR' ? el.closest('table') : el;
      const parts = el.tagName === 'TR'
        ? [box, ...box.querySelectorAll('thead,tbody,tfoot,tr,td,th')] : [el];
      const touched = [...new Set([...parts, ...cells])];
      const saved = touched.map(x => x.getAttribute('style'));
      const before = printed();
      for (const part of parts) {
        force(part, 'display', 'block');
        if (el.tagName === 'TR') force(part, 'width', 'auto');
      }
      for (const c of cells) {
        force(c, 'width', 'auto');
        force(c, 'max-width', 'none');
        force(c, 'min-width', '0');
        force(c, 'float', 'none');
      }
      // keep it only if the page prints shorter: fixed-width cards would stack
      // into a longer column, and a page that no longer overflows the paper
      // is no longer shrunk to fit
      if (printed() > before * 1.01) {
        touched.forEach((x, i) => saved[i] === null ? x.removeAttribute('style')
                                                    : x.setAttribute('style', saved[i]));
        continue;
      }
      count++;
      changed = true;
    }
    if (!changed) break;
  }
  return count;
}
"""


def css_px(length: str) -> float:
    """A CSS length such as 0.5in or 12mm, in CSS px."""
    match = re.fullmatch(r"\s*([\d.]+)\s*([a-z]*)\s*", length.lower())
    if not match:
        raise ValueError(f"not a CSS length: {length!r}")
    return float(match.group(1)) * UNITS.get(match.group(2) or "px", 1.0)


def paper_width(margin: str, zoom: float) -> int:
    """The width Chromium lays a page out at for the PDF, in CSS px."""
    return round((LETTER[0] - 2 * css_px(margin)) / zoom)


def paper_height(margin: str, zoom: float) -> int:
    return round((LETTER[1] - 2 * css_px(margin)) / zoom)


def stack_tall_columns(page, selector: str, *, margin: str, zoom: float) -> int:
    """Stack long narrow columns inside selector at paper width; return how many."""
    if selector.strip().lower() in ("body", "html", ":root"):
        return 0  # the whole page: a sidebar would count as a column
    old = page.viewport_size
    page.emulate_media(media="print")
    page.set_viewport_size({"width": paper_width(margin, zoom),
                            "height": paper_height(margin, zoom)})
    try:
        return page.evaluate(STACK_JS, {"selector": selector,
                                        "height": paper_height(margin, zoom)})
    finally:
        if old:
            page.set_viewport_size(old)
        page.emulate_media(media=None)
