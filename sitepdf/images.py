"""Print very wide pictures smaller.

Chromium keeps every pixel of a PNG or WebP picture in the PDF. A page with
some 290 megapixels of them printed to a PDF of over 430 MB, and the browser
cannot hand over a PDF above about 384 MB ("Cannot create a string longer
than 0x1fffffe8 characters"). A picture 2,000 pixels wide is still about 265
pixels per inch across the 7.5 inch text column of a letter page.

Only the printed page changes; the archive keeps each picture as it was.
"""

MAX_WIDTH = 2000     # the usual cap, in pixels; 0 prints pictures as they are
JPEG_QUALITY = 0.85

# Each wide picture is loaded again in a way that lets the page read it (the
# replay answers pictures with Access-Control-Allow-Origin: *), drawn smaller
# on a white ground, since JPEG has no transparency, and put in place of the
# original. A width attribute keeps the layout as it was.
SHRINK_JS = """
async ({cap, quality}) => {
  let count = 0;
  for (const img of Array.from(document.images)) {
    const src = img.currentSrc || img.src;
    if (!img.complete || img.naturalWidth <= cap || !src) continue;
    if (/^data:image\\/svg|\\.svg([?#]|$)/i.test(src)) continue;  // drawn from shapes, no pixels
    try {
      const copy = new Image();
      copy.crossOrigin = "anonymous";
      copy.src = src;
      await copy.decode();
      if (copy.naturalWidth <= cap) continue;
      const canvas = document.createElement("canvas");
      canvas.width = cap;
      canvas.height = Math.max(1, Math.round(copy.naturalHeight * cap / copy.naturalWidth));
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#fff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(copy, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise(done => canvas.toBlob(done, "image/jpeg", quality));
      if (!blob) continue;
      // the width only: with a height too, CSS that limits the width
      // (max-width: 100%) would leave the height and stretch the picture
      if (!img.hasAttribute("width") && !img.hasAttribute("height"))
        img.setAttribute("width", img.naturalWidth);
      if (img.parentElement && img.parentElement.tagName === "PICTURE")
        img.parentElement.querySelectorAll("source").forEach(s => s.remove());
      img.removeAttribute("srcset");
      img.removeAttribute("sizes");
      img.loading = "eager";
      img.src = URL.createObjectURL(blob);
      await img.decode();
      count += 1;
    } catch (error) {
      // a picture that cannot be read or drawn is printed as it is
    }
  }
  return count;
}
"""


def shrink_images(page, max_width: int = MAX_WIDTH) -> int:
    """Redraw the page's pictures wider than max_width pixels at that width; returns how many."""
    if max_width <= 0:
        return 0
    return page.evaluate(SHRINK_JS, {"cap": max_width, "quality": JPEG_QUALITY})
