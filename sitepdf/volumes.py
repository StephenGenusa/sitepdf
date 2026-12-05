"""Write PDFs of a limited size that link to each other, and an index of them.

Only one volume is merged at a time, so memory follows the volume size. Links
to a page in another volume open that file, so the files must stay together
under their names.
"""
import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from sitepdf.assemble import build_toc, merge_pdfs, rewrite_links, save_atomically
from sitepdf.manifest import PageEntry, entry_title
from sitepdf.progress import Progress
from sitepdf.split import part_path, split_entries


@dataclass
class Location:
    """Where a printed page sits in its volume."""
    file: str
    start: int
    count: int
    # destination points in PDF coordinates, which cross-file links use as given
    top: tuple[float, float]
    anchors: dict[str, tuple[int, tuple[float, float]]]


def _slug(title: str) -> str:
    return re.sub(r"[^\w-]+", "-", title).strip("-")[:30]


def pack_volumes(entries: list[PageEntry], work_dir: Path,
                 max_bytes: int) -> list[tuple[str, list[PageEntry]]]:
    """(label, entries) per volume, in order, by the size of the page PDFs.

    A top-level heading's pages stay together unless they alone exceed
    max_bytes. A single page larger than that gets a volume of its own.
    """
    groups: list[tuple[str, list[PageEntry]]] = []  # (heading title, its pages)
    heading, new_group = "", True
    for entry in entries:
        if entry.level <= 1:
            heading, new_group = entry.title if entry.url is None else "", True
        if entry.url is None or entry.status != "rendered" or not entry.pdf_name:
            continue
        if new_group:
            groups.append((heading, []))
            new_group = False
        groups[-1][1].append(entry)

    number: dict[int, int] = {}  # id(entry) -> volume
    names: list[list[str]] = []  # the headings in each volume
    used = 0
    for title, pages in groups:
        sizes = [(work_dir / e.pdf_name).stat().st_size for e in pages]
        if names and used and used + sum(sizes) > max_bytes:
            names.append([])
            used = 0
        for entry, size in zip(pages, sizes):
            if not names or (used and used + size > max_bytes):
                names.append([])
                used = 0
            used += size
            number[id(entry)] = len(names) - 1
            if title:
                names[-1].append(title)

    def label(index: int) -> str:
        titles = [_slug(t) for t in names[index]]
        ends = dict.fromkeys(titles[:1] + titles[-1:])
        return "-".join([f"vol{index + 1:02d}", *ends])

    parts = split_entries(entries, lambda e: label(number[id(e)]))
    return list(parts.items())


def _locate(entries: list[PageEntry], work_dir: Path, file: str,
            shown: Progress, done: dict[str, Location]) -> None:
    """Add the volume's pages to done, as merge_pdfs will place them."""
    start = 0
    for entry in entries:
        if entry.url is None:
            continue
        shown.update(len(done))
        with pymupdf.open(str(work_dir / entry.pdf_name)) as part:
            def point(page: int, to) -> tuple[float, float]:
                spot = pymupdf.Point(*(to or (0, 0))) * ~part[page].transformation_matrix
                return spot.x, spot.y

            anchors = {name: (start + dest["page"], point(dest["page"], dest.get("to")))
                       for name, dest in part.resolve_names().items()
                       if dest.get("page", -1) >= 0}
            done[entry.url] = Location(file, start, part.page_count,
                                       point(0, None), anchors)
            start += part.page_count


def write_index(parts: list[tuple[str, list[PageEntry]]],
                locations: dict[str, Location], output: Path) -> None:
    """A PDF listing every heading and page, each page linking into its volume."""
    doc = pymupdf.open()
    font = pymupdf.Font("cjk")  # built in; covers accented, Greek and Cyrillic titles
    writer = page = None
    links: list[dict] = []
    toc: list[list] = []
    y = 0.0

    def finish_page() -> None:
        if page is not None:
            writer.write_text(page)
            for link in links:
                page.insert_link(link)
            links.clear()

    for label, entries in parts:
        file = part_path(output, label).name
        rows = [(0, file, None)] + [(e.level, entry_title(e), e.url) for e in entries]
        for level, title, url in rows:
            if page is None or y > 790:
                finish_page()
                page = doc.new_page()
                writer = pymupdf.TextWriter(page.rect)
                y = 50.0
            if level == 0:
                toc.append([1, file, doc.page_count])
            x = 40 + 12 * level
            _, end = writer.append((x, y), title, font=font, fontsize=9)
            if url in locations:
                where = locations[url]
                links.append({"kind": pymupdf.LINK_GOTOR, "file": where.file,
                              "page": where.start, "to": pymupdf.Point(*where.top),
                              "from": pymupdf.Rect(x, y - 9, end.x, y + 3)})
            y += 13
    finish_page()
    doc.set_toc(toc)
    save_atomically(doc, output.with_name(f"{output.stem}-index{output.suffix}"))
    doc.close()


def write_volumes(entries: list[PageEntry], work_dir: Path, output: Path,
                  max_bytes: int, aliases: dict[str, str] | None = None,
                  progress: bool = False, wanted=None) -> dict:
    """Write the volumes and their index; return the files and link counts."""
    parts = pack_volumes(entries, work_dir, max_bytes)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    total = sum(1 for _, part in parts for e in part if e.url is not None)

    # where every page will be, needed before the first volume's links are made
    shown = Progress("Reading pages", total=total) if progress else Progress.silent()
    locations: dict[str, Location] = {}
    for label, part in parts:
        _locate(part, work_dir, part_path(output, label).name, shown, locations)
    shown.finish()

    files: list[tuple[Path, int]] = []
    missing: set[str] = set()
    local = cross = 0
    for number, (label, part) in enumerate(parts, start=1):
        path = part_path(output, label)
        count = sum(1 for e in part if e.url is not None)
        shown = (Progress(f"Merging volume {number} of {len(parts)}", total=count)
                 if progress else Progress.silent())
        doc, page_map, anchors = merge_pdfs(part, work_dir, shown)
        shown.step("Adding bookmarks...")
        doc.set_toc(build_toc(part, page_map))
        shown.step("Fixing links...")
        elsewhere = {url: where for url, where in locations.items()
                     if url not in page_map}
        counts = rewrite_links(doc, part, page_map, aliases, anchors, wanted,
                               missing, elsewhere)
        local += counts[0]
        cross += counts[1]
        shown.step(f"Saving {path.name} ({doc.page_count:,} pages)...")
        save_atomically(doc, path)
        files.append((path, doc.page_count))
        doc.close()
        shown.finish()
    write_index(parts, locations, output)
    return {"files": files, "links_rewritten": local, "cross_links": cross,
            "missing_links": sorted(missing)}
