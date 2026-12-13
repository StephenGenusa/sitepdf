from contextlib import nullcontext
from pathlib import Path

import pymupdf
import pytest

from sitepdf.archive import OutlineRow, open_archive
from sitepdf.modes import RenderMode, parse_when
from sitepdf.publish import (DELETED_PAGES, link_aliases, render_pages,
                             select_pages, settings_hash)
from sitepdf.manifest import entry_title

INTRO = "https://e.com/docs/intro"
A = "https://e.com/docs/a"
B = "https://e.com/docs/b"
C = "https://e.com/docs/c"


def make_pdf(path: Path, text: str = "page") -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(40):  # enough content to clear verify_pdf's 1024-byte floor
        page.insert_text((72, 72 + i * 14), f"{text} line {i} {'x' * (i % 7)}")
    doc.save(str(path))
    doc.close()


@pytest.fixture
def archive(tmp_path: Path):
    with open_archive(tmp_path / "s.sqlite") as a:
        yield a


def build(archive):
    run = archive.start_run("sync")
    for url, title in ((INTRO, "Welcome"), (A, "Page A"), (B, "Page B")):
        page = archive.ensure_page(url)
        archive.save_capture(page.id, run, html=b"<html/>", content_hash=url,
                             final_url=url + "/", title=title, files=[])
    archive.update_page(archive.get_page(B).id, status="deleted",
                        deleted_at="2026-09-20T00:00:00+00:00")
    archive.save_outline(run, [OutlineRow(1, "Intro", INTRO, True),
                               OutlineRow(1, "Other pages", None, False),
                               OutlineRow(2, "A", A, False),
                               OutlineRow(2, "B", B, False)])
    archive.finish_run(run, "done", {})
    archive.db.execute("UPDATE page_version SET captured_at=?",
                       ("2026-09-01T00:00:00+00:00",))
    archive.db.execute("UPDATE run SET started_at=? WHERE id=?",
                       ("2026-09-01T00:00:00+00:00", run))
    archive.db.commit()


def second_sync(archive):
    """On 2026-10-01 page A changes and page C appears."""
    run = archive.start_run("sync")
    archive.save_capture(archive.get_page(A).id, run, html=b"<html>2</html>",
                         content_hash="a2", final_url=A + "/",
                         title="Page A, revised", files=[])
    c = archive.ensure_page(C)
    archive.save_capture(c.id, run, html=b"<html>c</html>", content_hash="c",
                         final_url=C + "/", title="Page C", files=[])
    archive.save_outline(run, [OutlineRow(1, "Intro", INTRO, True),
                               OutlineRow(1, "Other pages", None, False),
                               OutlineRow(2, "A", A, False),
                               OutlineRow(2, "C", C, False)])
    archive.finish_run(run, "done", {})
    archive.db.execute("UPDATE page_version SET captured_at=? WHERE run_id=?",
                       ("2026-10-01T00:00:00+00:00", run))
    archive.db.execute("UPDATE run SET started_at=? WHERE id=?",
                       ("2026-10-01T00:00:00+00:00", run))
    archive.db.commit()


def as_of(day: str) -> RenderMode:
    return RenderMode(as_of=parse_when(day, end_of_day=True))


def since(day: str, include_deleted: bool = False) -> RenderMode:
    return RenderMode(since=parse_when(day, end_of_day=False),
                      include_deleted=include_deleted)


def page_rows(plan):
    return [(e.level, e.title, e.url) for e in plan.entries]


def default_plan(archive):
    return select_pages(archive, RenderMode())


def worker_for(renderer):
    return lambda: nullcontext(renderer)


def test_settings_hash_changes_with_settings():
    from sitepdf.images import MAX_WIDTH
    assert settings_hash(1.0, "0.5in", "") == settings_hash(1.0, "0.5in", "")
    assert settings_hash(1.0, "0.5in", "") != settings_hash(1.2, "0.5in", "")
    assert len(settings_hash(1.0, "0.5in", "x")) == 10
    # the default image width cap reuses pages printed before scaling existed
    assert settings_hash(1.0, "0.5in", "", max_image_width=MAX_WIDTH) == \
        settings_hash(1.0, "0.5in", "")
    assert settings_hash(1.0, "0.5in", "", max_image_width=0) != \
        settings_hash(1.0, "0.5in", "")
    assert settings_hash(1.0, "0.5in", "", max_image_width=1200) != \
        settings_hash(1.0, "0.5in", "", max_image_width=0)


def test_default_follows_the_newest_outline_and_skips_deleted_pages(archive):
    assert select_pages(archive, RenderMode()) is None  # no sync yet
    build(archive)
    plan = select_pages(archive, RenderMode())
    assert page_rows(plan) == [(1, "Intro", INTRO), (1, "Other pages", None),
                               (2, "A", A)]
    assert plan.entries[0].in_sidebar is True
    assert set(plan.versions) == {INTRO, A}


def test_default_prints_the_newest_versions(archive):
    build(archive)
    second_sync(archive)
    plan = select_pages(archive, RenderMode())
    assert [e.url for e in plan.entries if e.url] == [INTRO, A, C]
    assert plan.versions[A].title == "Page A, revised"


def test_include_deleted_adds_a_deleted_section(archive):
    build(archive)
    plan = select_pages(archive, RenderMode(include_deleted=True))
    assert page_rows(plan) == [(1, "Intro", INTRO), (1, "Other pages", None),
                               (2, "A", A), (1, DELETED_PAGES, None),
                               (2, "Page B", B)]
    deleted = plan.entries[-1]
    deleted.page_title = plan.versions[B].title
    assert entry_title(deleted) == "Page B (deleted 2026-09-20)"


def test_as_of_uses_the_outline_and_versions_of_that_date(archive):
    build(archive)
    second_sync(archive)
    assert select_pages(archive, as_of("2026-08-31")) is None
    plan = select_pages(archive, as_of("2026-09-15"))
    assert [e.url for e in plan.entries if e.url] == [INTRO, A, B]  # B not deleted yet
    assert plan.versions[A].title == "Page A"
    assert C not in plan.versions
    later = select_pages(archive, as_of("2026-10-01"))
    assert [e.url for e in later.entries if e.url] == [INTRO, A, C]
    assert later.versions[A].title == "Page A, revised"


def test_as_of_after_a_deletion_needs_include_deleted(archive):
    build(archive)
    plan = select_pages(archive, as_of("2026-09-25"))
    assert B not in plan.versions
    mode = RenderMode(as_of=parse_when("2026-09-25", end_of_day=True),
                      include_deleted=True)
    plan = select_pages(archive, mode)
    assert plan.entries[-2].title == DELETED_PAGES
    assert plan.entries[-1].url == B


def test_since_marks_new_and_updated_pages(archive):
    build(archive)
    second_sync(archive)
    plan = select_pages(archive, since("2026-09-15"))
    assert page_rows(plan) == [(1, "Other pages", None), (2, "A", A), (2, "C", C)]
    by_url = {e.url: e for e in plan.entries}
    assert by_url[A].prefix == "[updated] "
    assert by_url[C].prefix == "[new] "
    assert set(plan.versions) == {A, C}


def test_since_with_include_deleted_adds_pages_deleted_after_the_date(archive):
    build(archive)
    second_sync(archive)
    plan = select_pages(archive, since("2026-09-15", include_deleted=True))
    assert plan.entries[-1].url == B
    assert plan.entries[-1].prefix == ""
    plan = select_pages(archive, since("2026-09-25", include_deleted=True))
    assert B not in plan.versions


def test_since_with_nothing_new_selects_nothing(archive):
    build(archive)
    plan = select_pages(archive, since("2026-12-01"))
    assert plan.versions == {}


def test_render_pages_prints_the_plan_and_reuses_cache(archive, tmp_path):
    build(archive)
    calls = []

    def renderer(version, out_path):
        calls.append(version.final_url)
        make_pdf(out_path)
        return ["https://e.com/missing.js"]

    plan = default_plan(archive)
    counts = render_pages(plan.entries, plan.versions, tmp_path / "work",
                          open_worker=worker_for(renderer), settings_key="k")
    assert sorted(calls) == [A + "/", INTRO + "/"]  # B is deleted
    assert counts == {"rendered": 2, "cached": 0, "failed": 0, "misses": 2}
    by_url = {e.url: e for e in plan.entries}
    assert by_url[A].status == "rendered" and by_url[A].page_title == "Page A"
    assert by_url[A].pdf_name == f"{plan.versions[A].id}-k.pdf"

    again = default_plan(archive)
    counts = render_pages(again.entries, again.versions, tmp_path / "work",
                          open_worker=worker_for(renderer), settings_key="k")
    assert counts["cached"] == 2 and counts["rendered"] == 0
    assert len(calls) == 2


def test_render_pages_prints_deleted_pages_in_the_plan(archive, tmp_path):
    build(archive)

    def renderer(version, out_path):
        make_pdf(out_path)
        return []

    plan = select_pages(archive, RenderMode(include_deleted=True))
    counts = render_pages(plan.entries, plan.versions, tmp_path / "work",
                          open_worker=worker_for(renderer), settings_key="k")
    assert counts["rendered"] == 3
    assert plan.entries[-1].url == B and plan.entries[-1].status == "rendered"


def test_render_pages_marks_bad_output_failed_and_honors_limit(archive, tmp_path):
    build(archive)

    def broken(version, out_path):
        out_path.write_bytes(b"junk")
        return []

    plan = default_plan(archive)
    counts = render_pages(plan.entries, plan.versions, tmp_path / "work",
                          open_worker=worker_for(broken), settings_key="k", limit=1)
    assert counts["failed"] == 1 and counts["rendered"] == 0
    assert plan.entries[0].status == "failed"
    assert plan.entries[2].status == "pending"  # limit reached before A


def test_render_pages_continues_past_a_renderer_exception(archive, tmp_path):
    build(archive)

    def flaky(version, out_path):
        if version.final_url == INTRO + "/":
            out_path.write_bytes(b"partial")
            raise TimeoutError("goto timed out")
        make_pdf(out_path)
        return []

    plan = default_plan(archive)
    counts = render_pages(plan.entries, plan.versions, tmp_path / "work",
                          open_worker=worker_for(flaky), settings_key="k", workers=2)
    by_url = {e.url: e for e in plan.entries}
    assert by_url[INTRO].status == "failed"
    assert by_url[A].status == "rendered"
    assert counts["failed"] == 1 and counts["rendered"] == 1
    intro_version = plan.versions[INTRO]
    assert not (tmp_path / "work" / f"{intro_version.id}-k.pdf").exists()  # partial removed


def test_a_page_that_fails_once_is_retried_after_the_others(archive, tmp_path, capsys):
    build(archive)
    calls = []

    def flaky_once(version, out_path):
        calls.append(version.final_url)
        if version.final_url == INTRO + "/" and calls.count(INTRO + "/") == 1:
            raise TimeoutError("Page.goto: Timeout 60000ms exceeded")
        make_pdf(out_path)
        return []

    plan = default_plan(archive)
    counts = render_pages(plan.entries, plan.versions, tmp_path / "work",
                          open_worker=worker_for(flaky_once), settings_key="k", workers=2)
    assert counts["failed"] == 0 and counts["rendered"] == 2
    assert calls.count(INTRO + "/") == 2 and calls[-1] == INTRO + "/"  # retried last
    assert {e.url: e.status for e in plan.entries if e.url}[INTRO] == "rendered"
    assert "retrying" in capsys.readouterr().out


def test_a_page_that_fails_twice_is_reported_failed(archive, tmp_path):
    build(archive)
    calls = []

    def always_broken(version, out_path):
        calls.append(version.final_url)
        if version.final_url == INTRO + "/":
            out_path.write_bytes(b"junk")  # not a valid PDF
            return []
        make_pdf(out_path)
        return []

    plan = default_plan(archive)
    counts = render_pages(plan.entries, plan.versions, tmp_path / "work",
                          open_worker=worker_for(always_broken), settings_key="k")
    assert counts["failed"] == 1 and counts["rendered"] == 1
    assert calls.count(INTRO + "/") == 2


def test_render_pages_uses_several_workers(archive, tmp_path):
    build(archive)
    second_sync(archive)
    opened = []

    def open_worker():
        opened.append(1)

        def renderer(version, out_path):
            make_pdf(out_path)
            return []
        return nullcontext(renderer)

    plan = default_plan(archive)
    counts = render_pages(plan.entries, plan.versions, tmp_path / "work",
                          open_worker=open_worker, settings_key="k", workers=2)
    assert counts["rendered"] == 3
    assert len(opened) == 2


def test_link_aliases(archive):
    build(archive)
    archive.update_page(archive.get_page(B).id, redirected_to=A)
    aliases = link_aliases(archive, select_pages(archive, RenderMode()).versions)
    assert aliases[B] == A
    assert INTRO not in aliases  # final_url normalizes to the same key


def test_link_aliases_skip_pages_that_are_in_the_pdf(archive):
    build(archive)
    archive.update_page(archive.get_page(B).id, redirected_to=A)
    plan = select_pages(archive, RenderMode(include_deleted=True))
    assert B not in link_aliases(archive, plan.versions)


def test_prune_cache_removes_only_unused_cache_and_phase_1_files(tmp_path: Path):
    from sitepdf.publish import prune_cache
    work = tmp_path / "work"
    work.mkdir()
    kept, unused = "12-0123456789.pdf", "11-0123456789.pdf"
    for name in (kept, unused, "manifest.json", "manifest.json.tmp", "0003.pdf",
                 "notes.txt"):
        (work / name).write_bytes(b"x")
    (work / "sub").mkdir()
    (work / "sub" / "5-0123456789.pdf").write_bytes(b"x")
    assert prune_cache(work, {kept}) == 4
    assert sorted(p.name for p in work.iterdir()) == [kept, "notes.txt", "sub"]
    assert (work / "sub" / "5-0123456789.pdf").exists()
    assert prune_cache(tmp_path / "missing", set()) == 0


def test_settings_hash_changes_with_the_consent_mode():
    assert settings_hash(1.0, "0.5in", "", "reject") != settings_hash(1.0, "0.5in", "", "off")
    assert settings_hash(1.0, "0.5in", "", "reject") == settings_hash(1.0, "0.5in", "", "reject")


def test_every_print_job_is_guarded_by_the_watchdog(archive, tmp_path):
    from contextlib import nullcontext
    build(archive)
    labels = []

    class Dog:
        def guard(self, label):
            labels.append(label)
            return nullcontext()

    def ok(version, out_path):
        make_pdf(out_path)
        return []

    plan = default_plan(archive)
    render_pages(plan.entries, plan.versions, tmp_path / "work",
                 open_worker=worker_for(ok), settings_key="k", watchdog=Dog())
    assert sorted(labels) == sorted(plan.versions)


def test_link_aliases_include_redirect_titles_seen_by_the_sync(archive):
    build(archive)
    archive.save_alias("https://e.com/docs/a-old-title", A)
    archive.save_alias("https://e.com/docs/a-older-title", "https://e.com/docs/a-old-title")
    archive.save_alias(INTRO, A)  # INTRO is a printed page of its own: its links stay on it
    archive.save_alias("https://e.com/docs/loop", "https://e.com/docs/loop")
    aliases = link_aliases(archive, select_pages(archive, RenderMode()).versions)
    assert aliases["https://e.com/docs/a-old-title"] == A
    assert aliases["https://e.com/docs/a-older-title"] == A  # followed to the printed page
    assert INTRO not in aliases and "https://e.com/docs/loop" not in aliases
