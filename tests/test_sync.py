from pathlib import Path

import pytest

from sitepdf.archive import open_archive
from sitepdf.capture import VisitResult
from sitepdf.sidebar import NavNode
from sitepdf.sync import SyncSettings, note_redirect, reload_pages, run_sync
from sitepdf.urls import Scope

INTRO = "https://e.com/docs/intro"
A = "https://e.com/docs/a"
B = "https://e.com/docs/b"
C = "https://e.com/docs/c"
SCOPE = Scope("e.com", "/docs/")


def loaded(url, body="", *, links=(), content=None, title=None, files=(),
           canonical=None, read_canonical=True):
    head = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    html = f"<html><head>{head}</head><body><main>{body}</main></body></html>"
    content = content or f"hash-of-{url}"
    return VisitResult("loaded", url, status=200, server_html=html.encode(),
                       etag=f'"{content}"', check_hash=f"check-{content}",
                       final_url=url, content_hash=content,
                       title=title or url.rsplit("/", 1)[-1],
                       links=list(links), files=list(files),
                       canonical=canonical if read_canonical else None)


def unchanged(url, status=304):
    return VisitResult("unchanged", url, status=status)


def gone(url):
    return VisitResult("gone", url, status=404)


def redirect(url, to):
    return VisitResult("redirect", url, status=301, redirect_to=to)


def failed(url):
    return VisitResult("error", url, error="timeout")


class FakeVisit:
    def __init__(self, results: dict):
        self.results = results
        self.calls: list[str] = []

    def __call__(self, url, stored):
        self.calls.append(url)
        result = self.results[url]
        return result.pop(0) if isinstance(result, list) else result


@pytest.fixture
def archive(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as a:
        yield a


def sync(archive, visit, start, *, sidebar=(), sitemap=(), settings=None, pauses=None,
         scope=SCOPE):
    log = pauses if pauses is not None else []
    return run_sync(archive, start_url=INTRO, scope=scope, start=start,
                    sidebar=list(sidebar), sitemap_urls=list(sitemap), visit=visit,
                    settings=settings or SyncSettings(delay=3.0, jitter=0.0,
                                                      check_delay=0.5),
                    pause=lambda delay, jitter: log.append(delay))


def versions(archive, url) -> int:
    page = archive.get_page(url)
    return archive.db.execute("SELECT COUNT(*) FROM page_version WHERE page_id=?",
                              (page.id,)).fetchone()[0]


def first_sync(archive):
    start = loaded(INTRO, '<a href="/docs/a">a</a>', links=[A, "https://e.com/blog/x"])
    visit = FakeVisit({A: loaded(A, '<a href="/docs/b">b</a>', links=[B]),
                       B: loaded(B, "b")})
    return sync(archive, visit, start), visit


def test_first_sync_records_every_page_once(archive):
    pauses = []
    start = loaded(INTRO, "", links=[A, "https://e.com/blog/x"])
    visit = FakeVisit({A: loaded(A, "", links=[B]), B: loaded(B, "")})
    stats = sync(archive, visit, start, pauses=pauses)
    assert visit.calls == [A, B]
    assert (stats.visited, stats.loaded, stats.new_versions) == (3, 3, 3)
    assert [p.url for p in archive.pages_with_status("current")] == [A, B, INTRO]
    assert all(versions(archive, u) == 1 for u in (INTRO, A, B))
    assert archive.get_page(A).etag == f'"hash-of-{A}"'
    assert pauses == [3.0, 3.0]
    run = archive.last_run("sync")
    assert [r.url for r in archive.outline(run)] == [INTRO, None, A, B]


def test_unchanged_pages_cost_one_visit_and_no_new_version(archive):
    first_sync(archive)
    pauses = []
    start = loaded(INTRO, '<a href="/docs/a">a</a>', links=[A])
    visit = FakeVisit({A: unchanged(A), B: unchanged(B, status=200)})
    stats = sync(archive, visit, start, pauses=pauses)
    assert visit.calls == [A, B]  # B found through A's stored links and the archive
    assert (stats.new_versions, stats.unchanged) == (0, 2)
    assert all(versions(archive, u) == 1 for u in (INTRO, A, B))
    assert pauses == [3.0, 0.5]
    assert archive.get_page(B).status == "current"


def test_changed_page_gets_a_new_version(archive):
    first_sync(archive)
    start = loaded(INTRO, '<a href="/docs/a">a</a>', links=[A])
    visit = FakeVisit({A: loaded(A, "new text", links=[B], content="v2", title="A2"),
                       B: unchanged(B)})
    stats = sync(archive, visit, start)
    assert stats.new_versions == 1
    assert versions(archive, A) == 2
    assert archive.newest_version(archive.get_page(A).id).title == "A2"


def test_same_page_redirect_is_followed_and_remembered(archive):
    start = loaded(INTRO, "", links=[A])
    visit = FakeVisit({A: redirect(A, A + "/"), A + "/": loaded(A + "/", "")})
    sync(archive, visit, start)
    assert visit.calls == [A, A + "/"]
    page = archive.get_page(A)
    assert page.status == "current" and page.fetch_url == A + "/"
    visit = FakeVisit({A + "/": unchanged(A + "/")})
    sync(archive, visit, loaded(INTRO, "", links=[A]))
    assert visit.calls == [A + "/"]  # one request on later runs


def test_gone_and_redirected_pages_are_deleted(archive):
    start = loaded(INTRO, "", links=[A, B, C])
    sync(archive, FakeVisit({A: loaded(A), B: loaded(B), C: loaded(C)}), start)
    visit = FakeVisit({A: gone(A), B: redirect(B, C), C: unchanged(C)})
    stats = sync(archive, visit, loaded(INTRO, "", links=[A, B]))
    assert stats.deleted == 2
    a, b = archive.get_page(A), archive.get_page(B)
    assert a.status == "deleted" and a.deleted_at and a.redirected_to is None
    assert b.status == "deleted" and b.redirected_to == C
    assert archive.get_page(C).status == "current"


def test_page_no_longer_linked_becomes_unlisted(archive):
    first_sync(archive)
    visit = FakeVisit({A: unchanged(A), B: unchanged(B)})
    # the start page no longer links A, so A is reached only from the archive
    # list; B is still linked from A's stored HTML
    stats = sync(archive, visit, loaded(INTRO, ""))
    assert archive.get_page(A).status == "unlisted"
    assert archive.get_page(B).status == "current"
    assert stats.unlisted == 1


def test_mass_deletion_is_blocked_unless_allowed(archive):
    start = loaded(INTRO, "", links=[A, B, C])
    sync(archive, FakeVisit({A: loaded(A), B: loaded(B), C: loaded(C)}), start)
    stats = sync(archive, FakeVisit({A: gone(A), B: gone(B), C: gone(C)}),
                 loaded(INTRO, ""))
    assert stats.deletions_blocked == 3 and stats.deleted == 0
    assert archive.get_page(A).status != "deleted"
    stats = sync(archive, FakeVisit({A: gone(A), B: gone(B), C: gone(C)}),
                 loaded(INTRO, ""),
                 settings=SyncSettings(jitter=0.0, allow_mass_delete=True))
    assert stats.deleted == 3


def test_errors_are_retried_and_never_delete(archive):
    first_sync(archive)
    pauses = []
    visit = FakeVisit({A: [failed(A), failed(A), failed(A)], B: unchanged(B)})
    stats = sync(archive, visit, loaded(INTRO, "", links=[A]), pauses=pauses)
    assert visit.calls == [A, A, A, B]
    page = archive.get_page(A)
    assert page.status != "deleted" and page.last_error == "timeout"
    assert stats.errors == 1 and stats.error_urls == [A]
    assert pauses == [3.0, 3.0, 6.0, 0.5]


def test_a_visit_that_raises_is_an_error_not_the_end_of_the_run(archive):
    def visit(url, stored):
        if url == A:
            raise RuntimeError("Page.content: the page is navigating")
        return loaded(url)

    stats = sync(archive, visit, loaded(INTRO, "", links=[A, B]))
    assert stats.errors == 1 and stats.error_urls == [A]
    assert archive.last_run("sync") is not None
    assert archive.get_page(B).status == "current"
    assert versions(archive, B) == 1


def test_pages_outside_todays_scope_leave_the_outline(archive):
    old = "https://e.com/docs/old/x"
    sync(archive, FakeVisit({A: loaded(A), old: loaded(old)}),
         loaded(INTRO, "", links=[A, old]))
    narrower = Scope("e.com", "/docs/", excludes=("/docs/old/",))
    visit = FakeVisit({A: unchanged(A)})
    sync(archive, visit, loaded(INTRO, "", links=[A, old]), scope=narrower)
    assert old not in visit.calls
    urls = [r.url for r in archive.outline(archive.last_run("sync"))]
    assert A in urls and old not in urls
    assert archive.get_page(old) is not None  # kept in the archive


def test_same_page_redirect_loop_is_an_error_not_a_deletion(archive):
    sync(archive, FakeVisit({A: loaded(A)}), loaded(INTRO, "", links=[A]))
    visit = FakeVisit({A: redirect(A, A + "/"), A + "/": redirect(A + "/", A)})
    sync(archive, visit, loaded(INTRO, "", links=[A]))
    assert visit.calls == [A, A + "/"] * 3  # the hop limit, then an error
    page = archive.get_page(A)
    assert page.status == "current" and page.deleted_at is None
    assert page.last_error == "redirect loop"


def test_unchanged_page_fills_a_missing_content_type(archive):
    start = loaded(INTRO, "")
    start.content_type = None
    sync(archive, FakeVisit({}), start)
    version = archive.newest_version(archive.get_page(INTRO).id)
    assert version.content_type is None
    again = loaded(INTRO, "")
    again.content_type = "text/html; charset=windows-1252"
    sync(archive, FakeVisit({}), again)
    assert versions(archive, INTRO) == 1
    assert archive.newest_version(archive.get_page(INTRO).id).content_type == \
        "text/html; charset=windows-1252"
    other = loaded(INTRO, "")
    other.content_type = "text/html; charset=utf-8"
    sync(archive, FakeVisit({}), other)  # an existing value is kept
    assert archive.newest_version(archive.get_page(INTRO).id).content_type == \
        "text/html; charset=windows-1252"


def test_host_and_scheme_variants_share_one_page(archive):
    start = loaded(INTRO, "", links=["http://www.e.com/docs/a"])
    visit = FakeVisit({A: loaded(A)})
    sync(archive, visit, start)
    assert visit.calls == [A]
    assert archive.get_page(A).status == "current"
    assert archive.get_page("http://www.e.com/docs/a") is None


def test_error_still_follows_links_from_stored_html(archive):
    first_sync(archive)
    visit = FakeVisit({A: failed(A), B: unchanged(B)})
    sync(archive, visit, loaded(INTRO, ""))  # only the archive lists A and B
    assert archive.get_page(B).status == "current"


def test_deleted_page_that_returns_is_current_again(archive):
    start = loaded(INTRO, "", links=[A, B, C])
    sync(archive, FakeVisit({A: loaded(A), B: loaded(B), C: loaded(C)}), start)
    sync(archive, FakeVisit({A: gone(A), B: unchanged(B), C: unchanged(C)}),
         loaded(INTRO, "", links=[B, C]))
    assert archive.get_page(A).status == "deleted"
    sync(archive, FakeVisit({A: loaded(A), B: unchanged(B), C: unchanged(C)}),
         loaded(INTRO, "", links=[A, B, C]))
    page = archive.get_page(A)
    assert page.status == "current" and page.deleted_at is None


def test_max_pages_and_limit(archive):
    start = loaded(INTRO, "", links=[A, B, C])
    results = {A: loaded(A), B: loaded(B), C: loaded(C)}
    visit = FakeVisit(results)
    sync(archive, visit, start, settings=SyncSettings(jitter=0.0, max_pages=2))
    assert visit.calls == [A]  # the start page counts as the first visit

    with_limit = FakeVisit(results)
    sync(archive, with_limit, loaded(INTRO, "", links=[A, B, C]),
         settings=SyncSettings(jitter=0.0, limit=2))
    assert len(with_limit.calls) == 1  # start + 1 more full load


def test_sidebar_order_and_files_are_counted(archive):
    from sitepdf.archive import RecordedFile
    css = RecordedFile("https://e.com/s.css", 200, {"content-type": "text/css"}, b"h1{}")
    broken = RecordedFile("https://e.com/broken.js", 0, {}, None)
    start = loaded(INTRO, "", links=[], files=[css, broken])
    sidebar = [NavNode("Intro", INTRO), NavNode("Guide", None, [NavNode("B", B)])]
    stats = sync(archive, FakeVisit({B: loaded(B)}), start, sidebar=sidebar)
    assert (stats.files_downloaded, stats.files_reused, stats.files_failed) == (1, 0, 1)
    run = archive.last_run("sync")
    rows = archive.outline(run)
    assert [(r.level, r.title, r.url, r.in_sidebar) for r in rows] == [
        (1, "Intro", INTRO, True), (1, "Guide", None, True), (2, "B", B, True)]


def test_sidebar_urls_on_another_host_spelling_match_the_pages(archive):
    # e.g. llms.txt lists anaconda.com while the site is browsed at www.anaconda.com
    start = loaded(INTRO, "", links=[])
    sidebar = [NavNode("Guide", None, [NavNode("B", "http://www.e.com/docs/b")])]
    sync(archive, FakeVisit({B: loaded(B)}), start, sidebar=sidebar)
    rows = archive.outline(archive.last_run("sync"))
    assert [(r.level, r.title, r.url) for r in rows] == [
        (1, "Intro", INTRO), (1, "Guide", None), (2, "B", B)]


def test_page_is_fetched_by_the_url_as_first_seen(archive):
    raw = "https://e.com/docs/a/index.html"
    start = loaded(INTRO, "", links=[raw])
    visit = FakeVisit({raw: loaded(raw)})
    sync(archive, visit, start)
    assert visit.calls == [raw]
    page = archive.get_page(A)
    assert page is not None and page.fetch_url == raw
    assert archive.get_page(raw) is None


def test_progress_lines_leave_the_results_unchanged(archive, capsys):
    start = loaded(INTRO, "", links=[A, "https://e.com/blog/x"])
    visit = FakeVisit({A: loaded(A, "", links=[B]), B: loaded(B, "")})
    stats = run_sync(archive, start_url=INTRO, scope=SCOPE, start=start, sidebar=[],
                     sitemap_urls=[], visit=visit,
                     settings=SyncSettings(delay=0, jitter=0, check_delay=0),
                     pause=lambda delay, jitter: None, progress=True)
    assert (stats.visited, stats.loaded, stats.new_versions) == (3, 3, 3)
    assert [p.url for p in archive.pages_with_status("current")] == [A, B, INTRO]
    # output is captured, not a terminal, so the first count prints as a line
    assert "Visiting pages: 2 done, 1 waiting" in capsys.readouterr().out


A_EN = "https://e.com/docs/en/a"


def test_page_naming_another_canonical_page_is_a_redirect_to_it(archive):
    start = loaded(INTRO, "", links=[A_EN, A])
    visit = FakeVisit({A_EN: loaded(A_EN, "", canonical=A), A: loaded(A, "")})
    stats = sync(archive, visit, start)
    assert visit.calls == [A_EN, A]
    assert archive.get_page(A_EN) is None
    assert versions(archive, A) == 1
    assert [p.url for p in archive.pages_with_status("current")] == [A, INTRO]
    assert stats.new_versions == 2


def test_canonical_page_found_only_through_the_duplicate_is_still_visited(archive):
    start = loaded(INTRO, "", links=[A_EN])
    visit = FakeVisit({A_EN: loaded(A_EN, "", canonical=A), A: loaded(A, "")})
    sync(archive, visit, start)
    assert visit.calls == [A_EN, A]
    assert archive.get_page(A).status == "current"


def test_archived_duplicate_becomes_a_redirect_on_the_next_sync(archive):
    # an archive made before canonical links were read
    start = loaded(INTRO, "", links=[A, A_EN])
    sync(archive, FakeVisit({A: loaded(A, ""),
                             A_EN: loaded(A_EN, "", canonical=A, read_canonical=False)}),
         start)
    assert archive.get_page(A_EN).status == "current"
    # unchanged pages are judged from their stored HTML
    visit = FakeVisit({A: unchanged(A), A_EN: unchanged(A_EN)})
    sync(archive, visit, start)
    page = archive.get_page(A_EN)
    assert (page.status, page.redirected_to) == ("deleted", A)
    assert archive.get_page(A).status == "current"


@pytest.mark.parametrize("target", [
    A,                              # names itself
    "https://other.com/docs/a",     # another site
    "https://e.com/blog/a",         # outside the scope
])
def test_canonical_link_that_is_not_another_page_here_is_ignored(archive, target):
    start = loaded(INTRO, "", links=[A])
    visit = FakeVisit({A: loaded(A, "", canonical=target)})
    sync(archive, visit, start)
    assert visit.calls == [A]
    assert versions(archive, A) == 1


def test_pages_naming_each_other_keep_one_copy(archive):
    start = loaded(INTRO, "", links=[A])
    visit = FakeVisit({A: loaded(A, "", canonical=B), B: loaded(B, "", canonical=A)})
    sync(archive, visit, start)
    assert archive.get_page(A) is None
    assert versions(archive, B) == 1


def test_start_page_is_kept_whatever_its_canonical_link_says(archive):
    start = loaded(INTRO, "", links=[A], canonical="https://e.com/docs/")
    visit = FakeVisit({A: loaded(A, ""), "https://e.com/docs": loaded("https://e.com/docs", "")})
    sync(archive, visit, start)
    assert versions(archive, INTRO) == 1


class FakeWatchdog:
    def __init__(self):
        self.labels = []

    def guard(self, label):
        from contextlib import nullcontext
        self.labels.append(label)
        return nullcontext()


def test_every_visit_is_guarded_by_the_watchdog(archive):
    dog = FakeWatchdog()
    start = loaded(INTRO, "", links=[A])
    visit = FakeVisit({A: [failed(A), loaded(A, "")]})
    run_sync(archive, start_url=INTRO, scope=SCOPE, start=start, sidebar=[],
             sitemap_urls=[], visit=visit,
             settings=SyncSettings(delay=0, jitter=0, check_delay=0),
             pause=lambda delay, jitter: None, watchdog=dog)
    assert dog.labels == [A, A]  # the retry is guarded too


def test_without_following_links_only_the_given_pages_are_visited(archive):
    start = loaded(INTRO, "", links=[A, B])
    visit = FakeVisit({A: loaded(A, "", links=[C]), B: loaded(B, "")})
    settings = SyncSettings(delay=0, jitter=0, check_delay=0, follow_links=False)
    stats = sync(archive, visit, start, sidebar=[NavNode("", A, [])], settings=settings)
    assert visit.calls == [A]
    assert stats.visited == 2


LIST = SyncSettings(delay=0, jitter=0, check_delay=0, follow_links=False)
OTHER = "https://e.com/wiki/Method"  # outside SCOPE, as a canonical article can be


def outline_urls(archive):
    return [r.url for r in archive.outline(archive.last_run("sync"))]


def test_a_listed_redirect_title_gives_way_to_its_canonical_article(archive):
    start = loaded(INTRO, "")
    visit = FakeVisit({A: loaded(A, "", canonical=OTHER), OTHER: loaded(OTHER, "")})
    sync(archive, visit, start, sidebar=[NavNode("", INTRO, []), NavNode("", A, [])],
         settings=LIST, scope=Scope("e.com", "/"))
    assert visit.calls == [A, OTHER]
    assert archive.get_page(A) is None
    assert versions(archive, OTHER) == 1
    assert outline_urls(archive) == [INTRO, OTHER]


def test_the_page_a_redirect_leads_to_is_visited_next_not_last(archive):
    # at the end of a long list the article was still not stored when a run was
    # stopped, so every later run loaded the redirect title again
    start = loaded(INTRO, "")
    visit = FakeVisit({A: loaded(A, "", canonical=OTHER), OTHER: loaded(OTHER, ""),
                       B: loaded(B, "")})
    sync(archive, visit, start, settings=LIST, scope=Scope("e.com", "/"),
         sidebar=[NavNode("", INTRO, []), NavNode("", A, []), NavNode("", B, [])])
    assert visit.calls == [A, OTHER, B]


def test_a_list_outline_is_the_list_alone(archive):
    first_sync(archive)  # archives A and B by crawling
    start = loaded(INTRO, "")
    visit = FakeVisit({B: loaded(B, "")})
    sync(archive, visit, start, sidebar=[NavNode("", INTRO, []), NavNode("", B, [])],
         settings=LIST)
    assert visit.calls == [B]  # A is archived but not listed: not visited
    assert outline_urls(archive) == [INTRO, B]  # and no "Other pages"


def test_sidebar_entry_for_a_duplicate_points_to_its_canonical_page(archive):
    start = loaded(INTRO, "")
    visit = FakeVisit({A_EN: loaded(A_EN, "", canonical=A), A: loaded(A, "")})
    sync(archive, visit, start, sidebar=[NavNode("Page A", A_EN, [])])
    rows = archive.outline(archive.last_run("sync"))
    assert [(r.title, r.url, r.in_sidebar) for r in rows if r.url == A] == [("Page A", A, True)]
    assert A_EN not in [r.url for r in rows]


def throttled(url, retry_after=None):
    return VisitResult("error", url, error="HTTP 429", retry_after=retry_after)


def test_a_429_waits_as_told_then_slows_the_rest_of_the_run(archive):
    pauses = []
    start = loaded(INTRO, "", links=[A, B])
    visit = FakeVisit({A: [throttled(A, retry_after=10.0), loaded(A, "")], B: loaded(B, "")})
    settings = SyncSettings(delay=3.0, jitter=0.0, check_delay=0.5)
    stats = sync(archive, visit, start, pauses=pauses, settings=settings)
    assert visit.calls == [A, A, B]
    assert stats.errors == 0
    # 3.0 before A, 10.0 as Retry-After said, then B waits twice the old delay
    assert pauses == [3.0, 10.0, 6.0]
    assert settings.delay == 6.0 and settings.check_delay == 1.0


def test_a_429_without_retry_after_waits_a_minute_and_long_waits_are_capped(archive):
    pauses = []
    start = loaded(INTRO, "", links=[A, B])
    visit = FakeVisit({A: [throttled(A), loaded(A, "")],
                       B: [throttled(B, retry_after=3600.0), loaded(B, "")]})
    sync(archive, visit, start, pauses=pauses,
         settings=SyncSettings(delay=40.0, jitter=0.0, check_delay=0.5))
    assert pauses == [40.0, 60.0, 60.0, 600.0]  # the page delay stops at 60 s


def reload(archive, visit, pattern, pauses=None):
    log = pauses if pauses is not None else []
    return reload_pages(archive, matches=lambda url: url.endswith(pattern), visit=visit,
                        settings=SyncSettings(delay=3.0, jitter=0.0),
                        pause=lambda delay, jitter: log.append(delay))


def test_reload_visits_only_the_matching_pages_and_changes_nothing_else(archive):
    first_sync(archive)
    outline_run = archive.last_run("sync")
    before = {p.url: (p.status, p.last_checked)
              for p in archive.pages_with_status("current", "unlisted", "deleted")}
    visit = FakeVisit({A: loaded(A, "new text", content="changed")})
    stats = reload(archive, visit, "/docs/a")
    assert visit.calls == [A]
    assert (stats.visited, stats.loaded, stats.new_versions, stats.errors) == (1, 1, 1, 0)
    assert versions(archive, A) == 2 and versions(archive, B) == 1
    after = {p.url: (p.status, p.last_checked)
             for p in archive.pages_with_status("current", "unlisted", "deleted")}
    assert {u: v for u, v in after.items() if u != A} == \
           {u: v for u, v in before.items() if u != A}
    assert after[A][0] == "current"
    # printing still takes its outline from the full sync
    assert archive.last_run("sync") == outline_run
    assert [r.url for r in archive.outline(outline_run)] == [INTRO, None, A, B]


def test_reload_of_an_unchanged_page_makes_a_new_version_with_the_files_fetched_now(archive):
    from sitepdf.archive import RecordedFile
    first_sync(archive)
    picture = RecordedFile("https://e.com/big.gif", 200, {"content-type": "image/gif"}, b"gif")
    visit = FakeVisit({A: loaded(A, '<a href="/docs/b">b</a>', links=[B], files=[picture])})
    stats = reload(archive, visit, "/docs/a")
    assert (stats.new_versions, stats.files_downloaded) == (1, 1)
    assert versions(archive, A) == 2
    newest = archive.newest_version(archive.get_page(A).id)
    assert archive.version_assets(newest.id)["https://e.com/big.gif"].sha256 is not None


def test_reload_leaves_a_page_that_does_not_load_as_it_was(archive):
    first_sync(archive)
    pauses = []
    visit = FakeVisit({A: [failed(A), failed(A), gone(A)], B: loaded(B, "b")})
    stats = reload_pages(archive, matches=lambda url: url in (A, B), visit=visit,
                         settings=SyncSettings(delay=3.0, jitter=0.0),
                         pause=lambda delay, jitter: pauses.append(delay))
    assert visit.calls == [A, A, A, B]
    assert stats.error_urls == [A] and stats.loaded == 1
    assert archive.get_page(A).status == "current" and versions(archive, A) == 1


def test_reload_with_no_matching_page_visits_nothing(archive):
    first_sync(archive)
    visit = FakeVisit({})
    assert reload(archive, visit, "/docs/nowhere").visited == 0
    assert visit.calls == []


def test_only_visits_the_chosen_pages_and_keeps_the_rest_without_a_request(archive):
    first_sync(archive)  # INTRO, A and B are archived
    before = archive.get_page(A).last_checked
    start = loaded(INTRO, "")
    visit = FakeVisit({B: loaded(B, "new", content="changed"), C: loaded(C, "c")})
    listed = [NavNode("", u, []) for u in (INTRO, A, B, C)]
    settings = SyncSettings(delay=3.0, jitter=0.0, check_delay=0.5, follow_links=False,
                            only=lambda url: url == B)
    stats = sync(archive, visit, start, sidebar=listed, settings=settings)
    assert visit.calls == [B]  # A is archived: kept; C is not: left out
    assert versions(archive, B) == 2 and versions(archive, A) == 1
    assert archive.get_page(A).status == "current"
    assert archive.get_page(A).last_checked == before
    assert archive.get_page(C) is None
    assert (stats.deleted, stats.unlisted, stats.errors) == (0, 0, 0)
    assert outline_urls(archive) == [INTRO, A, B, C]


def test_a_redirect_title_that_was_never_a_page_is_remembered_as_an_alias(archive):
    # Wikipedia's /wiki/Algorithms is /wiki/Algorithm under another title; links
    # to it must still reach the article in the PDF
    start = loaded(INTRO, "")
    visit = FakeVisit({A: loaded(A, "", canonical=OTHER), OTHER: loaded(OTHER, ""),
                       B: redirect(B, OTHER)})
    sync(archive, visit, start,
         sidebar=[NavNode("", u, []) for u in (INTRO, A, B)],
         settings=LIST, scope=Scope("e.com", "/"))
    assert archive.get_page(A) is None and archive.get_page(B) is None
    assert archive.aliases() == {A: OTHER, B: OTHER}


def test_an_alias_follows_its_page_when_the_redirect_changes(archive):
    start = loaded(INTRO, "")
    listed = [NavNode("", INTRO, []), NavNode("", A, [])]
    sync(archive, FakeVisit({A: redirect(A, B), B: loaded(B, "")}), start,
         sidebar=listed, settings=LIST)
    sync(archive, FakeVisit({A: redirect(A, C), C: loaded(C, "")}), start,
         sidebar=listed, settings=LIST)
    assert archive.aliases() == {A: C}


def test_a_run_of_failed_pages_stops_the_sync_and_says_so(archive):
    first_sync(archive)  # INTRO, A and B are archived
    start = loaded(INTRO, "", links=[A, B, C])
    visit = FakeVisit({A: failed(A), B: failed(B), C: loaded(C)})
    stats = sync(archive, visit, start,
                 settings=SyncSettings(jitter=0.0, retries=1, max_failures_in_a_row=2))
    assert visit.calls == [A, B]  # C is never asked for
    assert stats.stopped_by_failures == 2
    # nothing the run did not reach is unlisted or deleted
    assert archive.get_page(A).status == "current"
    assert archive.get_page(B).status == "current"


def test_a_page_that_loads_resets_the_failure_count(archive):
    start = loaded(INTRO, "", links=[A, B, C])
    visit = FakeVisit({A: failed(A), B: loaded(B), C: failed(C)})
    stats = sync(archive, visit, start,
                 settings=SyncSettings(jitter=0.0, retries=1, max_failures_in_a_row=2))
    assert visit.calls == [A, B, C]
    assert stats.stopped_by_failures == 0 and stats.errors == 2


def test_failures_in_a_row_of_zero_never_stops_the_sync(archive):
    start = loaded(INTRO, "", links=[A, B, C])
    visit = FakeVisit({A: failed(A), B: failed(B), C: failed(C)})
    stats = sync(archive, visit, start,
                 settings=SyncSettings(jitter=0.0, retries=1, max_failures_in_a_row=0))
    assert visit.calls == [A, B, C] and stats.stopped_by_failures == 0


def test_a_run_of_failed_pages_stops_a_reload(archive):
    first_sync(archive)
    visit = FakeVisit({INTRO: failed(INTRO), A: failed(A), B: failed(B)})
    stats = reload_pages(archive, matches=lambda url: True, visit=visit,
                         settings=SyncSettings(delay=0.0, jitter=0.0, retries=1,
                                               max_failures_in_a_row=2),
                         pause=lambda delay, jitter: None)
    assert len(visit.calls) == 2 and stats.stopped_by_failures == 2


def http_redirect(url, to, status=301):
    return VisitResult("redirect", url, status=status, redirect_to=to,
                       redirect_status=status, redirect_headers=[["location", to]])


def test_note_redirect_keeps_http_redirects_only(archive):
    note_redirect(archive, http_redirect("http://e.com/a", "https://e.com/a"))
    note_redirect(archive, VisitResult("redirect", "https://e.com/stub",
                                       redirect_to="https://e.com/a",
                                       redirect_kind="script"))
    note_redirect(archive, VisitResult("loaded", "https://e.com/a", status=200))
    rows = archive.redirects()
    assert [(r.request_url, r.target, r.status_code, r.headers) for r in rows] == [
        ("http://e.com/a", "https://e.com/a", 301, [["location", "https://e.com/a"]])]


def test_a_loaded_page_stores_its_status_headers_and_request_url(archive):
    page = loaded(A, "a")
    page.headers = [["Content-Type", "text/html"]]
    page.request_headers = [["accept", "*/*"]]
    sync(archive, FakeVisit({A: page}), loaded(INTRO, "", links=[A]))
    version = archive.newest_version(archive.get_page(A).id)
    assert version.status_code == 200 and version.request_url == A
    assert version.headers == [["Content-Type", "text/html"]]
    assert version.request_headers == [["accept", "*/*"]]
    assert version.record_id.startswith("urn:uuid:")


def test_a_same_page_redirect_is_kept(archive):
    visit = FakeVisit({A: http_redirect(A, A + "/"), A + "/": loaded(A + "/", "")})
    sync(archive, visit, loaded(INTRO, "", links=[A]))
    assert [(r.request_url, r.target, r.status_code) for r in archive.redirects()] == [
        (A, A + "/", 301)]
    assert archive.aliases() == {}
    sync(archive, FakeVisit({A + "/": unchanged(A + "/")}), loaded(INTRO, "", links=[A]))
    assert len(archive.redirects()) == 1


def test_alias_kinds(archive):
    script = VisitResult("redirect", B, status=200, redirect_to=A, redirect_kind="script")
    copy = "https://e.com/docs/en/a"
    visit = FakeVisit({C: http_redirect(C, A), B: script,
                       copy: loaded(copy, "", canonical=A), A: loaded(A, "")})
    sync(archive, visit, loaded(INTRO, "", links=[C, B, copy, A]))
    kinds = dict(archive.db.execute("SELECT url, kind FROM alias"))
    assert kinds == {C: "http", B: "script", copy: "canonical"}
    assert [r.request_url for r in archive.redirects()] == [C]


def test_the_sync_run_keeps_its_info(archive):
    run_sync(archive, start_url=INTRO, scope=SCOPE, start=loaded(INTRO, ""),
             sidebar=[], sitemap_urls=[], visit=FakeVisit({}),
             settings=SyncSettings(delay=0, jitter=0, check_delay=0),
             pause=lambda delay, jitter: None, info={"tool": "x"})
    assert archive.run_info(archive.last_run("sync")) == {"tool": "x"}


def test_a_reload_keeps_its_info_and_stores_the_headers(archive):
    first_sync(archive)
    again = loaded(A, "a")
    again.headers = [["Content-Type", "text/html"]]
    reload_pages(archive, matches=lambda url: url == A, visit=FakeVisit({A: again}),
                 settings=SyncSettings(delay=0, jitter=0),
                 pause=lambda delay, jitter: None, info={"tool": "y"})
    run = archive.db.execute("SELECT id FROM run WHERE kind='reload'").fetchone()[0]
    assert archive.run_info(run) == {"tool": "y"}
    assert archive.newest_version(archive.get_page(A).id).headers == [
        ["Content-Type", "text/html"]]
