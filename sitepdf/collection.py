"""Several doc sources, each with its own archive, printed into one PDF by section."""
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import pymupdf

from sitepdf.assemble import save_atomically
from sitepdf.progress import Progress


@dataclass
class Source:
    title: str
    url: str
    scope: str | None = None
    excludes: list[str] = field(default_factory=list)
    hide_css: str = ""
    includes: list[str] = field(default_factory=list)


@dataclass
class SourcesFrom:
    """Build a section's sources from the links on a page, e.g. a versions list."""
    page: str
    link: str                 # regex on each link, with named groups
    url: str                  # template: {link} and the named groups
    title: str                # template, same fields
    one_per: str | None = None  # keep only the newest link per value of this group
    order: str = "newest"     # newest or oldest first


@dataclass
class Section:
    title: str
    sources: list[Source]
    sources_from: SourcesFrom | None = None


@dataclass
class Collection:
    title: str
    output: str
    name: str            # the collection file's stem, for the work folder
    sections: list[Section]


def load_collection(path: Path) -> Collection:
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path} is not valid TOML: {exc}") from None
    sections = []
    for raw in data.get("section", []):
        title = raw.get("title", "Untitled")
        sources = []
        for item in raw.get("source", []):
            if not item.get("url"):
                raise ValueError(f"source {item.get('title', '?')!r} in section "
                                 f"{title!r} needs a url")
            sources.append(Source(title=item.get("title", item["url"]), url=item["url"],
                                  scope=item.get("scope"),
                                  excludes=list(item.get("exclude", [])),
                                  hide_css=item.get("hide_css", ""),
                                  includes=list(item.get("include", []))))
        spec = raw.get("sources_from")
        sources_from = None
        if spec is not None:
            missing = [k for k in ("page", "link", "url", "title") if not spec.get(k)]
            if missing:
                raise ValueError(f"sources_from in section {title!r} needs "
                                 f"{', '.join(missing)}")
            sources_from = SourcesFrom(page=spec["page"], link=spec["link"],
                                       url=spec["url"], title=spec["title"],
                                       one_per=spec.get("one_per"),
                                       order=spec.get("order", "newest"))
        if not sources and sources_from is None:
            raise ValueError(f"section {title!r} has no [[section.source]]")
        sections.append(Section(title=title, sources=sources, sources_from=sources_from))
    if not sections:
        raise ValueError(f"{path} has no [[section]]")
    return Collection(title=data.get("title", path.stem),
                      output=data.get("output", f"{path.stem}.pdf"),
                      name=path.stem, sections=sections)


def _version(text: str) -> tuple[int, ...]:
    """Numbers in text, compared as numbers: 3.10 is newer than 3.9."""
    return tuple(int(n) for n in re.findall(r"\d+", text))


def expand_sources(spec: SourcesFrom, get=None) -> list[Source]:
    """One single-page source per matching link on spec.page."""
    from sitepdf import discover
    from sitepdf.discover import extract_links

    page = (get or discover.http_get)(spec.page)
    if page.status != 200:
        raise ValueError(f"could not read {spec.page} (HTTP {page.status})")
    picked: dict[str, tuple[re.Match, str]] = {}
    for link in extract_links(page.text, page.url):
        match = re.search(spec.link, link)
        if match is None:
            continue
        key = match.group(spec.one_per) if spec.one_per else link
        if key not in picked or _version(link) > _version(picked[key][1]):
            picked[key] = (match, link)
    items = sorted(picked.items(), key=lambda item: _version(item[0]),
                   reverse=spec.order != "oldest")
    sources = []
    for _, (match, link) in items:
        fields = {"link": link, **{k: v or "" for k, v in match.groupdict().items()}}
        url = spec.url.format(**fields)
        sources.append(Source(title=spec.title.format(**fields), url=url,
                              scope=urlsplit(url).path))
    return sources


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "source"


def source_argv(command: str, source: Source, collection: str, output: Path,
                common: list[str]) -> list[str]:
    """Command line for one source, run like any single site.

    Each source gets its own archive and work folder: sources on one host,
    e.g. several wiki pages, would otherwise share one archive.
    """
    argv = [command, source.url]
    if source.scope:
        argv += ["--scope", source.scope]
    for pattern in source.includes:
        argv += ["--include", pattern]
    for pattern in source.excludes:
        argv += ["--exclude", pattern]
    if source.hide_css:
        argv += ["--hide-css", source.hide_css]
    name = slug(source.title)
    argv += ["--archive", str(Path("archives") / collection / f"{name}.sqlite"),
             "--work-dir", str(Path("work") / collection / name)]
    return argv + ["--output", str(output), *common]


def merge_parts(parts: list[tuple[str, str, Path]], output: Path,
                progress: bool = False) -> int:
    """Join (section, source, pdf) parts; each source's bookmarks go two levels down."""
    doc = pymupdf.open()
    toc: list[list] = []
    current_section = None
    shown = Progress("Merging sources", total=len(parts)) if progress else Progress.silent()
    for done, (section, title, path) in enumerate(parts):
        shown.update(done)
        if not Path(path).is_file():
            continue
        with pymupdf.open(str(path)) as part:
            start = doc.page_count
            doc.insert_pdf(part)
            if section != current_section:
                toc.append([1, section, start + 1])
                current_section = section
            toc.append([2, title, start + 1])
            entries = [(level, text, page) for level, text, page, *_ in part.get_toc()]
            tops = [e for e in entries if e[0] == 1]
            shift = 2
            if len(tops) == 1 and tops[0][2] == 1 and entries[0] == tops[0]:
                # a one-page source's own title repeats the source entry
                entries, shift = entries[1:], 1
            toc.extend([level + shift, text, page + start] for level, text, page in entries)
    pages = doc.page_count
    if pages:
        doc.set_toc(toc)
        shown.step(f"Saving PDF ({pages:,} pages)...")
        save_atomically(doc, output)
    doc.close()
    shown.finish()
    return pages
