"""Sync: visit each page once, record what changed, and update page statuses."""
from collections import deque
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit, urlunsplit

from sitepdf.archive import Archive, OutlineRow, now_iso
from sitepdf.capture import VisitResult
from sitepdf.discover import canonical_link, extract_links
from sitepdf.manifest import build_entries
from sitepdf.progress import Progress, say
from sitepdf.render import pause_between
from sitepdf.sidebar import NavNode, sidebar_urls
from sitepdf.urls import Scope, bare_host, try_normalize

# redirects that land on the same page (e.g. a trailing slash) are followed
MAX_SAME_PAGE_REDIRECTS = 5
# a 429 (or a 503 with Retry-After) means slow down: wait as told, 60 s when
# the server does not say, never more than 10 minutes, then double the delays
# for the rest of the run, up to 60 s a page
THROTTLE_WAIT = 60.0
MAX_THROTTLE_WAIT = 600.0
MAX_DELAY = 60.0
# this many pages failing one after another, each after its retries, means the
# site is refusing us (a block, a User-Agent ban, the network gone) rather than
# a few bad pages; the run stops instead of failing through the rest of the list
MAX_FAILURES_IN_A_ROW = 20


@dataclass
class SyncSettings:
    delay: float = 3.0
    jitter: float = 0.5
    check_delay: float = 0.5
    max_pages: int = 2000
    limit: int | None = None
    allow_mass_delete: bool = False
    retries: int = 3
    follow_links: bool = True  # False for a URL list: visit only the given pages
    # only(url) -> bool: visit just these pages. Any other page that is in the
    # archive is kept as it is, without a request; one that is not is left out.
    only: object = None
    # stop after this many failed pages in a row; 0 never stops
    max_failures_in_a_row: int = MAX_FAILURES_IN_A_ROW


@dataclass
class SyncStats:
    visited: int = 0
    loaded: int = 0
    unchanged: int = 0
    new_versions: int = 0
    unlisted: int = 0
    deleted: int = 0
    deletions_blocked: int = 0
    errors: int = 0
    files_downloaded: int = 0
    files_reused: int = 0
    files_failed: int = 0
    error_urls: list[str] = field(default_factory=list)
    # the failures in a row that ended the run early, or 0
    stopped_by_failures: int = 0


def too_many_failures(settings: SyncSettings, in_a_row: int) -> bool:
    limit = settings.max_failures_in_a_row
    return limit > 0 and in_a_row >= limit


def say_stopped(in_a_row: int) -> None:
    say(f"Stopped: {in_a_row} pages in a row failed to load. The site may be "
        "refusing requests (blocked, rate limited, or the network is down). "
        "The pages loaded so far are saved; run the same command again later "
        "to continue.")


def outline_rows(archive: Archive, start_url: str, sidebar: list[NavNode],
                 scope: Scope, others: bool = True) -> list[OutlineRow]:
    """The outline: the sidebar, then archived pages it misses unless others is False."""
    # pages today's settings exclude stay in the archive but stop printing
    rest = [p.url for p in archive.pages_with_status("current", "unlisted")
            if scope.allows(p.url)] if others else []
    entries = build_entries(start_url, sidebar, rest, scope.prefix)
    return [OutlineRow(e.level, e.title, e.url, e.in_sidebar) for e in entries]


def note_redirect(archive: Archive, result) -> None:
    """Keep the 3xx answer of a visit that was redirected by the server.

    A script that sends the page elsewhere, or a canonical link, is not an
    HTTP answer and has no status, so it is not kept here.
    """
    if result.outcome == "redirect" and result.redirect_status and result.redirect_to:
        archive.save_redirect(result.requested_url, result.redirect_to,
                              result.redirect_status, result.redirect_headers or [])


def save_loaded(archive: Archive, run_id: int, url: str, result, stats: SyncStats,
                always_new: bool = False) -> None:
    """Store a page that loaded in full: a new version when its content changed, and its files.

    A page version keeps the files it was captured with, so files fetched for
    unchanged content are stored but the page still prints with its old ones.
    always_new stores a new version anyway, so the page prints with these files.
    """
    now = now_iso()
    page = archive.ensure_page(url)
    newest = archive.newest_version(page.id)
    if always_new or newest is None or newest.content_hash != result.content_hash:
        archive.save_capture(page.id, run_id, html=result.server_html,
                             content_hash=result.content_hash,
                             final_url=result.final_url or result.requested_url,
                             title=result.title, files=result.files,
                             content_type=result.content_type,
                             request_url=result.requested_url,
                             status_code=result.status or None,
                             headers=result.headers,
                             request_headers=result.request_headers)
        stats.new_versions += 1
    else:
        archive.save_files(result.files)
        if newest.content_type is None and result.content_type:
            archive.set_version_content_type(newest.id, result.content_type)
    archive.update_page(page.id, fetch_url=result.requested_url,
                        last_seen=now, last_checked=now, last_error=None,
                        etag=result.etag, last_modified=result.last_modified,
                        check_hash=result.check_hash)
    stats.loaded += 1
    for f in result.files:
        if f.reused_version_id is not None:
            stats.files_reused += 1
        elif f.status > 0:
            stats.files_downloaded += 1
        else:
            stats.files_failed += 1


def reload_pages(archive: Archive, *, matches, visit, settings: SyncSettings,
                 pause=pause_between, watchdog=None,
                 info: dict | None = None) -> SyncStats:
    """Load again, in full, only the archived pages whose address matches.

    No other page is visited, not even the start page, so nothing is found,
    unlisted or deleted and the outline stays as the last sync left it. The
    run is stored as a "reload", because printing takes its outline from the
    last "sync" run. Each page gets a new version even when its text is the
    same, so that it prints with the files fetched now, e.g. one left out
    before. A matching page that does not load is left as it was.
    """
    stats = SyncStats()
    run_id = archive.start_run("reload", info)
    pages = [p for p in archive.pages_with_status("current", "unlisted") if matches(p.url)]
    in_a_row = 0
    for index, page in enumerate(pages):
        if index:
            pause(settings.delay, settings.jitter)
        fetch_url = page.fetch_url or page.url
        result = None
        for attempt in range(1, settings.retries + 1):
            try:
                with watchdog.guard(fetch_url) if watchdog else nullcontext():
                    result = visit(fetch_url, page)
            except Exception as exc:  # one page must never end the run
                result = VisitResult("error", fetch_url, error=str(exc))
            note_redirect(archive, result)
            if result.outcome != "error" or attempt == settings.retries:
                break
            pause(settings.delay * attempt, settings.jitter)
        stats.visited += 1
        if result.outcome == "loaded":
            save_loaded(archive, run_id, page.url, result, stats, always_new=True)
            say(f"  reloaded {page.url}")
            in_a_row = 0
        else:
            stats.errors += 1
            stats.error_urls.append(page.url)
            say(f"  {page.url}: not reloaded ({result.error or result.outcome})")
            in_a_row = in_a_row + 1 if result.outcome == "error" else 0
            if too_many_failures(settings, in_a_row):
                stats.stopped_by_failures = in_a_row
                say_stopped(in_a_row)
                break
    archive.finish_run(run_id, "done", asdict(stats))
    return stats


def run_sync(archive: Archive, *, start_url: str, scope: Scope, start,
             sidebar: list[NavNode], sitemap_urls: list[str], visit,
             settings: SyncSettings, pause=pause_between,
             progress: bool = False, watchdog=None,
             info: dict | None = None) -> SyncStats:
    stats = SyncStats()
    shown = (Progress("Visiting pages", rate_unit="pages") if progress
             else Progress.silent())
    run_id = archive.start_run("sync", info)
    current_before = {p.url for p in archive.pages_with_status("current", "unlisted")}
    start_parts = urlsplit(start_url)
    discovered: set[str] = set()
    seen: set[str] = set()
    live: list[str] = []
    candidates: dict[str, str | None] = {}  # url -> redirected_to
    queue: deque[str] = deque()
    raw_for: dict[str, str] = {}  # queued key -> first raw URL seen for it
    duplicate_of: dict[str, str] = {}  # page -> the canonical page it gave way to

    def canonical(raw: str) -> str | None:
        """Normalize, and use the start page's scheme and host for the same site."""
        url = try_normalize(raw)
        if url is None:
            return None
        parts = urlsplit(url)
        if bare_host(parts.netloc) == bare_host(start_parts.netloc):
            url = urlunsplit(parts._replace(scheme=start_parts.scheme,
                                            netloc=start_parts.netloc))
        return url

    def same_site(raw: str) -> str:
        """Give a URL on this site the start page's scheme and host; keep its path."""
        parts = urlsplit(raw)
        if bare_host(parts.netloc) == bare_host(start_parts.netloc):
            return urlunsplit(parts._replace(scheme=start_parts.scheme,
                                             netloc=start_parts.netloc))
        return raw

    def same_site_tree(nodes: list[NavNode]) -> list[NavNode]:
        return [NavNode(n.title, same_site(n.url) if n.url else None,
                        same_site_tree(n.children)) for n in nodes]

    def is_same_page_redirect(result, url: str) -> bool:
        return (result.outcome == "redirect" and bool(result.redirect_to)
                and canonical(result.redirect_to) == url)

    def enqueue(raw: str, found: bool = True, front: bool = False) -> None:
        url = canonical(raw)
        if url is None or not scope.allows(url):
            return
        if found:
            discovered.add(url)
        if url not in seen:
            seen.add(url)
            raw_for.setdefault(url, same_site(raw))
            (queue.appendleft if front else queue.append)(url)

    def canonical_elsewhere(url: str, raw: str | None) -> str | None:
        """The other page on this site that `url` names as canonical, if any."""
        target = canonical(raw) if raw else None
        if (target is None or target == url or url == start_url
                or not scope.allows(target) or duplicate_of.get(target) == url):
            # pages naming each other keep the second one
            return None
        return target

    def stored_canonical(page_id: int) -> str | None:
        newest = archive.newest_version(page_id)
        if newest is None:
            return None
        return canonical_link(archive.version_html(newest), newest.final_url)

    def enqueue_stored_links(page_id: int) -> None:
        if not settings.follow_links:
            return
        newest = archive.newest_version(page_id)
        if newest is not None:
            for link in extract_links(archive.version_html(newest), newest.final_url):
                enqueue(link)

    def slow_down(url: str, retry_after: float | None) -> None:
        wait = min(MAX_THROTTLE_WAIT, THROTTLE_WAIT if retry_after is None else retry_after)
        say(f"  {url}: the server asked us to slow down; waiting {wait:.0f} s, "
            "then slowing the rest of the run")
        pause(wait, 0.0)
        settings.delay = max(settings.delay, min(settings.delay * 2, MAX_DELAY))
        settings.check_delay = max(settings.check_delay,
                                   min(settings.check_delay * 2, MAX_DELAY))

    def visit_page(url: str, stored):
        fetch_url = (stored.fetch_url if stored is not None and stored.fetch_url
                     else raw_for.get(url, url))
        for hop in range(MAX_SAME_PAGE_REDIRECTS + 1):
            if hop:
                pause(settings.check_delay, settings.jitter)
            for attempt in range(1, settings.retries + 1):
                try:
                    with watchdog.guard(fetch_url) if watchdog else nullcontext():
                        result = visit(fetch_url, stored)
                except Exception as exc:  # one page must never end the run
                    result = VisitResult("error", fetch_url, error=str(exc))
                note_redirect(archive, result)  # also one that lands on the same page
                if result.outcome != "error":
                    break
                if attempt < settings.retries:
                    if result.retry_after is not None or result.error == "HTTP 429":
                        slow_down(fetch_url, result.retry_after)
                    else:
                        pause(settings.delay * attempt, settings.jitter)
            if not is_same_page_redirect(result, url):
                return result
            fetch_url = result.redirect_to
        return VisitResult("error", fetch_url, error="redirect loop")

    def record(url: str, result) -> bool:
        """Apply one visit result. Return True when the page loaded in full."""
        stats.visited += 1
        now = now_iso()
        outcome = result.outcome
        if outcome in ("loaded", "unchanged"):
            # a copy of another page, e.g. /docs/en/x naming /docs/x, is a redirect
            if outcome == "loaded":
                raw = result.canonical
            else:
                stored = archive.get_page(url)
                raw = stored_canonical(stored.id) if stored is not None else None
            target = canonical_elsewhere(url, raw)
            if target is not None:
                duplicate_of[url] = target
                outcome = "redirect"
                result = VisitResult("redirect", result.requested_url,
                                     status=result.status, redirect_to=target,
                                     redirect_kind="canonical")
        if outcome == "loaded":
            save_loaded(archive, run_id, url, result, stats)
            live.append(url)
            if settings.follow_links:
                for link in result.links:
                    enqueue(link)
            return True
        page = archive.get_page(url)
        if outcome == "unchanged" and page is not None:
            fields = dict(fetch_url=result.requested_url, last_seen=now,
                          last_checked=now, last_error=None)
            if result.status == 200:
                fields.update(etag=result.etag, last_modified=result.last_modified)
            archive.update_page(page.id, **fields)
            stats.unchanged += 1
            live.append(url)
            enqueue_stored_links(page.id)
            return False
        if outcome == "gone":
            if page is not None:
                candidates[url] = None
            return False
        if outcome == "redirect":
            target = canonical(result.redirect_to or "")
            if target and target != url:
                # links to this address must still find the page in the PDF,
                # also when it was never a page itself, e.g. a redirect title
                archive.save_alias(url, target, result.redirect_kind)
            if page is not None:
                candidates[url] = target if target and scope.allows(target) else None
            if result.redirect_to:
                # next, not last: a run that is stopped must not leave the
                # page unstored behind an address that is already visited
                enqueue(result.redirect_to, found=url in discovered, front=True)
            return False
        stats.errors += 1
        stats.error_urls.append(url)
        if page is not None:
            archive.update_page(page.id, last_error=result.error or "error",
                                last_checked=now)
            enqueue_stored_links(page.id)
        return False

    # e.g. llms.txt may spell the host without www; outline keys must match pages
    sidebar = same_site_tree(sidebar)
    seen.add(start_url)
    discovered.add(start_url)
    record(start_url, start)
    for url in sidebar_urls(sidebar):
        enqueue(url)
    for url in sitemap_urls:
        enqueue(url)
    if settings.follow_links:
        # a URL list visits only its own pages
        for page in archive.pages_with_status("current", "unlisted"):
            enqueue(page.url, found=False)

    visits = 1
    last_full = True  # the start page loaded in full
    in_a_row = 0  # pages that failed one after another
    while queue and visits < settings.max_pages:
        if settings.limit is not None and stats.loaded >= settings.limit:
            break
        url = queue.popleft()
        if settings.only is not None and not settings.only(url):
            page = archive.get_page(url)
            if page is not None and archive.newest_version(page.id) is not None:
                live.append(url)
                enqueue_stored_links(page.id)
            continue
        pause(settings.delay if last_full else settings.check_delay, settings.jitter)
        result = visit_page(url, archive.get_page(url))
        visits += 1
        errors_before = stats.errors
        last_full = record(url, result)
        in_a_row = in_a_row + 1 if stats.errors > errors_before else 0
        extra = f"{len(queue):,} waiting"
        if stats.errors:
            extra += f", {stats.errors:,} errors"
        shown.update(stats.visited, extra)
        if too_many_failures(settings, in_a_row):
            stats.stopped_by_failures = in_a_row
            break
    shown.finish()
    if stats.stopped_by_failures:
        say_stopped(stats.stopped_by_failures)

    now = now_iso()
    for url in live:
        page = archive.get_page(url)
        status = "current" if url in discovered else "unlisted"
        if status == "unlisted":
            stats.unlisted += 1
        archive.update_page(page.id, status=status, deleted_at=None,
                            redirected_to=None)
    doomed = [u for u in candidates if u not in live]
    losing = sum(1 for u in doomed if u in current_before)
    if (current_before and losing > len(current_before) / 2
            and not settings.allow_mass_delete):
        stats.deletions_blocked = losing
    else:
        for url in doomed:
            page = archive.get_page(url)
            if page.status != "deleted":
                archive.update_page(page.id, status="deleted", deleted_at=now,
                                    redirected_to=candidates[url])
                stats.deleted += 1

    def final(raw: str) -> str:
        """The page a sidebar address ended at, following duplicates to their canonical page."""
        url, hops = canonical(raw), 0
        if url not in duplicate_of:
            return raw
        while url in duplicate_of and hops < 10:
            url, hops = duplicate_of[url], hops + 1
        return url

    def to_canonical(nodes: list[NavNode]) -> list[NavNode]:
        return [NavNode(n.title, final(n.url) if n.url else None, to_canonical(n.children))
                for n in nodes]

    archive.save_outline(run_id, outline_rows(archive, start_url, to_canonical(sidebar),
                                              scope, others=settings.follow_links))
    archive.finish_run(run_id, "done", asdict(stats))
    return stats
