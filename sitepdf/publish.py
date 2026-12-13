"""Turn the newest archived versions into page PDFs for assembly."""
import hashlib
from contextlib import nullcontext
import re
from dataclasses import dataclass
from pathlib import Path

from sitepdf.archive import Archive, PageRow, VersionRow
from sitepdf.manifest import PageEntry
from sitepdf.modes import RenderMode
from sitepdf.progress import Progress
from sitepdf.render import verify_pdf
from sitepdf.urls import try_normalize
from sitepdf.workers import run_workers

DELETED_PAGES = "Deleted pages"

CACHE_NAME = re.compile(r"^\d+-[0-9a-f]{10}\.pdf$")
PHASE_1_NAME = re.compile(r"^\d{4}\.pdf$")
PHASE_1_FILES = {"manifest.json", "manifest.json.tmp"}


def prune_cache(work_dir: Path, keep: set[str]) -> int:
    """Delete unused cached PDFs and phase 1 leftovers in work_dir; return the count."""
    if not work_dir.is_dir():
        return 0
    removed = 0
    for path in work_dir.iterdir():
        if not path.is_file():
            continue
        name = path.name
        stale = ((CACHE_NAME.match(name) and name not in keep)
                 or name in PHASE_1_FILES or PHASE_1_NAME.match(name))
        if stale:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def settings_hash(zoom: float, margin: str, hide_css: str, consent: str = "off",
                  max_image_width: int | None = None) -> str:
    """The key of a printed page's settings; a page printed with another key is printed again.

    The usual picture width cap is left out of the key, so pages printed
    before pictures were scaled are reused; --force prints them again.
    """
    from sitepdf.consent import VERSION as CONSENT_VERSION
    from sitepdf.images import MAX_WIDTH
    from sitepdf.layout import VERSION as LAYOUT_VERSION
    key = (f"{zoom}|{margin}|{hide_css}|{consent}:{CONSENT_VERSION}"
           f"|layout:{LAYOUT_VERSION}")
    if max_image_width is not None and max_image_width != MAX_WIDTH:
        key += f"|images:{max_image_width}"
    key = key.encode("utf-8")
    return hashlib.sha256(key).hexdigest()[:10]


@dataclass
class Plan:
    entries: list[PageEntry]
    versions: dict[str, VersionRow]  # page URL -> the version to print


def _deleted(page: PageRow, as_of: str | None) -> bool:
    """Whether the page was deleted at the time being printed."""
    if page.status != "deleted":
        return False
    if as_of is None or page.deleted_at is None:
        return True
    return page.deleted_at <= as_of


def select_pages(archive: Archive, mode: RenderMode) -> Plan | None:
    """Choose the outline, pages, and versions to print; None if no sync fits."""
    as_of = mode.as_of.iso if mode.as_of else None
    since = mode.since.iso if mode.since else None
    run_id = (archive.last_run_before("sync", as_of) if as_of
              else archive.last_run("sync"))
    if run_id is None:
        return None
    versions: dict[str, VersionRow] = {}
    prefixes: dict[str, str] = {}
    gone: list[tuple[PageRow, VersionRow]] = []
    for page in archive.pages_with_status("current", "unlisted", "deleted"):
        version = (archive.version_at(page.id, as_of) if as_of
                   else archive.newest_version(page.id))
        if version is None:
            continue
        deleted = _deleted(page, as_of)
        if deleted and not mode.include_deleted:
            continue
        if since is not None:
            if deleted:
                if page.deleted_at is None or page.deleted_at < since:
                    continue
            elif version.captured_at < since:
                continue
            else:
                first = archive.first_version(page.id)
                prefixes[page.url] = ("[new] " if first.captured_at >= since
                                      else "[updated] ")
        versions[page.url] = version
        if deleted:
            gone.append((page, version))

    gone_urls = {page.url for page, _ in gone}
    entries: list[PageEntry] = []
    for row in archive.outline(run_id):
        if row.url is not None and (row.url not in versions or row.url in gone_urls):
            continue
        entries.append(PageEntry(index=len(entries), title=row.title, level=row.level,
                                 url=row.url, in_sidebar=row.in_sidebar,
                                 prefix=prefixes.get(row.url, "") if row.url else ""))
    if gone:
        entries.append(PageEntry(index=len(entries), title=DELETED_PAGES, level=1,
                                 url=None))
        for page, version in gone:
            day = (page.deleted_at or "")[:10]
            entries.append(PageEntry(
                index=len(entries), title=version.title or page.url, level=2,
                url=page.url, suffix=f" (deleted {day})" if day else " (deleted)"))
    printed = {e.url for e in entries if e.url is not None}
    return Plan(entries, {url: v for url, v in versions.items() if url in printed})


def link_aliases(archive: Archive, versions: dict[str, VersionRow]) -> dict[str, str]:
    """Map other URLs of printed pages (redirects, raw final URLs) to their keys."""
    aliases: dict[str, str] = {}
    seen = archive.aliases()
    for url in seen:
        # follow e.g. old title -> newer title -> the article, to a printed page
        target, hops = seen[url], 0
        while target not in versions and target in seen and hops < 10:
            target, hops = seen[target], hops + 1
        if url not in versions and target in versions:
            aliases[url] = target
    for page in archive.pages_with_status("deleted"):
        if page.redirected_to and page.url not in versions:
            aliases[page.url] = page.redirected_to
    for url, version in versions.items():
        alias = try_normalize(version.final_url)
        if alias and alias != url:
            aliases[alias] = url
    return aliases


def render_pages(entries: list[PageEntry], versions: dict[str, VersionRow],
                 work_dir: Path, *, open_worker, settings_key: str, workers: int = 1,
                 force: bool = False, limit: int | None = None,
                 verbose: bool = False, progress: bool = False, watchdog=None) -> dict:
    """Print each entry's version, reusing cached PDFs, on `workers` threads."""
    work_dir.mkdir(parents=True, exist_ok=True)
    counts = {"rendered": 0, "cached": 0, "failed": 0, "misses": 0}

    def finish(entry: PageEntry, version: VersionRow, name: str) -> None:
        entry.status = "rendered"
        entry.pdf_name = name
        entry.page_title = version.title

    jobs = []
    for entry in entries:
        version = versions.get(entry.url) if entry.url is not None else None
        if version is None:
            continue
        if limit is not None and counts["cached"] + len(jobs) >= limit:
            break
        name = f"{version.id}-{settings_key}.pdf"
        if not force and verify_pdf(work_dir / name):
            counts["cached"] += 1
            finish(entry, version, name)
        else:
            jobs.append((entry, version, name))

    def call(render, job):
        entry, version, name = job
        with watchdog.guard(entry.url) if watchdog else nullcontext():
            return render(version, work_dir / name)

    def run(batch: list, threads: int, last_try: bool) -> list:
        """Print a batch; return the jobs that failed."""
        failed = []
        shown = (Progress("Retrying" if last_try else "Printing", total=len(batch))
                 if progress and batch else Progress.silent())
        shown.update(0)
        for done, (job, misses, error) in enumerate(
                run_workers(batch, open_worker, call, threads), start=1):
            entry, version, name = job
            out = work_dir / name
            problem = None
            if error is not None:
                out.unlink(missing_ok=True)
                problem = f": {error}"
            else:
                counts["misses"] += len(misses)
                if verbose:
                    for url in misses:
                        shown.note(f"  not in the archive: {url}")
                if not verify_pdf(out):
                    problem = ""
            if problem is None:
                counts["rendered"] += 1
                finish(entry, version, name)
            elif last_try:
                entry.status = "failed"
                counts["failed"] += 1
                shown.note(f"FAILED to print {entry.url}{problem}")
            else:
                shown.note(f"  retrying later: {entry.url}{problem}")
                failed.append(job)
            extra = f"{len(failed) + counts['failed']:,} failed" if (
                failed or counts["failed"]) else ""
            shown.update(done, extra)
        shown.finish()
        return failed

    # a page that fails, e.g. a timeout while several browsers are busy, gets
    # one more try after the others, with a single browser
    retry = run(jobs, workers, last_try=False)
    if retry:
        run(retry, 1, last_try=True)
    return counts
