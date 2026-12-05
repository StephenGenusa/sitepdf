"""Merge page PDFs, build the outline, rewrite internal links."""
import os
import sys
from pathlib import Path
from urllib.parse import unquote

import pymupdf

from sitepdf.manifest import PageEntry, entry_title
from sitepdf.progress import Progress
from sitepdf.urls import try_normalize

# remove unused objects and compress; the duplicate-object search of levels 3
# and 4 took hours on large merged manuals and made the files no smaller
SAVE_OPTIONS = {"garbage": 1, "deflate": True}


class _DropLinkWarnings:
    """PyMuPDF's message stream, without "skipping bad link / annot item N."

    insert_pdf prints that for each named link it cannot copy, thousands per
    merge, breaking the progress line; _restore_named_links adds those links
    back. Other messages still reach stdout.
    """
    PREFIX = "skipping bad link / annot item"

    def __init__(self):
        self._dropping = False

    def write(self, text: str) -> None:
        if text.startswith(self.PREFIX):
            self._dropping = True  # print() sends the newline in its own write
            return
        if self._dropping and text.strip() == "":
            self._dropping = False
            return
        self._dropping = False
        sys.stdout.write(text)

    def flush(self) -> None:
        sys.stdout.flush()


pymupdf.set_messages(stream=_DropLinkWarnings())


def save_atomically(doc, output: Path) -> None:
    """Save to a temporary file beside output, then rename it over output.

    A crash or Ctrl+C during a long save then leaves the old PDF in place.
    """
    output = Path(output)
    tmp = output.with_name(output.name + ".tmp")
    try:
        doc.save(str(tmp), **SAVE_OPTIONS)
        os.replace(tmp, output)
    finally:
        tmp.unlink(missing_ok=True)


Anchor = tuple[int, tuple | None]  # merged page number, point on that page


def merge_pdfs(entries: list[PageEntry], work_dir: Path,
               shown: Progress | None = None
               ) -> tuple[pymupdf.Document, dict[str, tuple[int, int]],
                          dict[str, dict[str, Anchor]]]:
    """Join the page PDFs; also return each page's anchors, from Chromium's named dests."""
    doc = pymupdf.open()
    page_map: dict[str, tuple[int, int]] = {}
    anchors: dict[str, dict[str, Anchor]] = {}
    shown = shown or Progress.silent()
    for entry in entries:
        if entry.status != "rendered" or not entry.pdf_name:
            continue
        shown.update(len(page_map))
        with pymupdf.open(str(work_dir / entry.pdf_name)) as part:
            start = doc.page_count
            doc.insert_pdf(part)
            names = part.resolve_names()
            _restore_named_links(doc, part, start, names)
            page_map[entry.url] = (start, part.page_count)
            anchors[entry.url] = {name: (start + dest["page"], dest.get("to"))
                                  for name, dest in names.items()
                                  if dest.get("page", -1) >= 0}
    return doc, page_map, anchors


def _restore_named_links(doc: pymupdf.Document, part: pymupdf.Document, start: int,
                         names: dict) -> None:
    """Re-add the part's links to its own anchors as page jumps.

    Chromium saves a link to #anchor on the same page as a named link, and
    insert_pdf drops named links, e.g. the Built-in Functions table.
    """
    for pno in range(part.page_count):
        for link in part[pno].get_links():
            if link["kind"] != pymupdf.LINK_NAMED:
                continue
            dest = names.get(link.get("nameddest") or link.get("name") or "")
            if not dest or dest.get("page", -1) < 0:
                continue
            jump = {"kind": pymupdf.LINK_GOTO, "from": link["from"],
                    "page": start + dest["page"]}
            if dest.get("to"):
                jump["to"] = pymupdf.Point(*dest["to"])
            doc[start + pno].insert_link(jump)


def _first_descendant_page(entries: list[PageEntry], header_pos: int,
                           page_map: dict) -> int | None:
    header = entries[header_pos]
    for entry in entries[header_pos + 1:]:
        if entry.level <= header.level:
            break
        if entry.url in page_map:
            return page_map[entry.url][0]
    return None


def build_toc(entries: list[PageEntry], page_map: dict) -> list[list]:
    toc = []
    for pos, entry in enumerate(entries):
        if entry.url in page_map:
            page = page_map[entry.url][0]
        elif entry.url is None:
            page = _first_descendant_page(entries, pos, page_map)
            if page is None:
                continue
        else:
            continue  # failed or skipped page
        toc.append([entry.level, entry_title(entry), page + 1])
    # set_toc requires each level to be at most parent level + 1; clamp gaps
    fixed = []
    prev_level = 0
    for level, title, page in toc:
        level = min(level, prev_level + 1)
        fixed.append([level, title, page])
        prev_level = level
    return fixed


def _fragment_page(doc: pymupdf.Document, start: int, count: int,
                   fragment: str) -> int:
    needle = fragment.replace("-", " ").replace("_", " ").strip()
    if needle:
        for pno in range(start, start + count):
            if doc[pno].search_for(needle):
                return pno
    return start


def rewrite_links(doc: pymupdf.Document, entries: list[PageEntry],
                  page_map: dict, aliases: dict[str, str] | None = None,
                  anchors: dict[str, dict[str, Anchor]] | None = None,
                  wanted=None, missing: set[str] | None = None,
                  elsewhere: dict | None = None):
    """Turn web links to merged pages into jumps; return how many changed.

    With elsewhere (url -> volumes.Location), links to those pages open the
    other PDF, and the result is (jumps in this PDF, links to other PDFs).

    Links to pages that wanted(url) accepts but the PDF lacks go into missing.
    """
    # map merged page number -> source url, so relative URIs can be resolved
    page_source: dict[int, str] = {}
    for url, (start, count) in page_map.items():
        for pno in range(start, start + count):
            page_source[pno] = url

    rewritten = crossed = 0
    for pno in range(doc.page_count):
        page = doc[pno]
        for link in page.get_links():
            if link["kind"] != pymupdf.LINK_URI:
                continue
            uri = link["uri"]
            base = page_source.get(pno)
            fragment = uri.split("#", 1)[1] if "#" in uri else ""
            target = try_normalize(uri, base=base)
            if target is None:
                continue
            target = (aliases or {}).get(target, target)
            if elsewhere and target in elsewhere:
                where = elsewhere[target]
                dest, point = where.anchors.get(unquote(fragment),
                                                (where.start, where.top))
                page.delete_link(link)
                page.insert_link({"kind": pymupdf.LINK_GOTOR, "from": link["from"],
                                  "file": where.file, "page": dest,
                                  "to": pymupdf.Point(*point)})
                crossed += 1
                continue
            if target not in page_map:
                if wanted is not None and missing is not None and wanted(target):
                    missing.add(target)
                continue
            start, count = page_map[target]
            jump = {"kind": pymupdf.LINK_GOTO, "from": link["from"], "page": start}
            if fragment:
                # the anchor's recorded position is exact and instant; a text
                # search over every page of the target is the slow fallback
                known = (anchors or {}).get(target, {}).get(unquote(fragment))
                if known is not None:
                    jump["page"] = known[0]
                    if known[1]:
                        jump["to"] = pymupdf.Point(*known[1])
                else:
                    jump["page"] = _fragment_page(doc, start, count, fragment)
            page.delete_link(link)
            page.insert_link(jump)
            rewritten += 1
    return rewritten if elsewhere is None else (rewritten, crossed)


def assemble(entries: list[PageEntry], work_dir: Path, output: Path,
             aliases: dict[str, str] | None = None, progress: bool = False,
             wanted=None) -> dict:
    total = sum(1 for e in entries if e.status == "rendered" and e.pdf_name)
    shown = Progress("Merging", total=total) if progress else Progress.silent()
    doc, page_map, anchors = merge_pdfs(entries, work_dir, shown)
    shown.step("Adding bookmarks...")
    doc.set_toc(build_toc(entries, page_map))
    shown.step("Fixing links...")
    missing: set[str] = set()
    links = rewrite_links(doc, entries, page_map, aliases, anchors, wanted, missing)
    shown.step(f"Saving PDF ({doc.page_count:,} pages)...")
    save_atomically(doc, output)
    pages = doc.page_count
    doc.close()
    shown.finish()
    return {"pages": pages, "links_rewritten": links, "missing_links": sorted(missing)}
