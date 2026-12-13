import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pymupdf
import pytest

from site_pdf import (ScopeMismatch, apply_stored_settings, main, parse_args,
                      resolve_paths, resolve_site, visit_start)
from sitepdf.archive import OutlineRow, SiteRow, open_archive
from sitepdf.capture import VisitResult
from sitepdf.discover import Fetched
from sitepdf.profiles.docusaurus import DOCUSAURUS
from sitepdf.profiles.quarto import QUARTO

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://vllm-sr.ai/docs/intro"


def docusaurus_html() -> str:
    return (FIXTURES / "docusaurus_sample.html").read_text(encoding="utf-8")


def test_defaults():
    args = parse_args([URL])
    assert args.url == URL
    assert (args.zoom, args.delay, args.jitter, args.margin) == (1.0, 3.0, 0.5, "0.5in")
    assert args.output is None and args.work_dir is None
    assert args.limit is None and args.force is False
    assert args.scope is None and args.profile is None
    assert args.include == [] and args.exclude == []
    assert args.max_pages == 2000 and args.check_delay == 0.5
    assert args.hide_css == ""
    assert args.command == "run"
    assert args.archive is None and args.verbose is False
    assert args.max_asset_size == 125.0 and args.asset_max_age == 7.0
    assert args.workers == 4
    assert args.allow_mass_delete is False
    assert args.include_deleted is False and args.as_of is None and args.since is None


def test_url_is_required():
    with pytest.raises(SystemExit):
        parse_args([])


def test_zoom_range_enforced():
    assert parse_args([URL, "--zoom", "0.8"]).zoom == 0.8
    with pytest.raises(SystemExit):
        parse_args([URL, "--zoom", "2.5"])


def test_repeatable_filters_and_profile_choice():
    args = parse_args([URL, "--include", "a", "--include", "b", "--exclude", "c",
                       "--profile", "docusaurus", "--scope", "docs"])
    assert args.include == ["a", "b"] and args.exclude == ["c"]
    assert args.profile == "docusaurus" and args.scope == "docs"
    with pytest.raises(SystemExit):
        parse_args([URL, "--profile", "hugo"])


def test_resolve_paths_name_files_after_host_and_docs_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = parse_args(["https://www.example.com/docs/a"])
    out, work, archive = resolve_paths(args)
    assert out is None  # named later from the render mode
    assert work == Path("work") / "example.com-docs"
    assert archive == Path("archives") / "example.com-docs.sqlite"
    assert args.name == "example.com-docs"
    args = parse_args(["https://www.jetbrains.com/help/pycharm/getting-started.html"])
    assert resolve_paths(args)[2].name == "jetbrains.com-help-pycharm.sqlite"
    assert resolve_paths(parse_args(["https://example.com/"]))[2].name == "example.com.sqlite"


def test_an_existing_host_archive_keeps_its_name_when_it_covers_the_url(tmp_path,
                                                                       monkeypatch):
    monkeypatch.chdir(tmp_path)
    with open_archive(tmp_path / "archives" / "docs.e.com.sqlite") as a:
        a.save_site(SiteRow("https://docs.e.com/uv/", "docs.e.com", "/uv/", [], [],
                            "mkdocs"))
    out, work, archive = resolve_paths(parse_args(["https://docs.e.com/uv/guides/"]))
    assert archive == Path("archives") / "docs.e.com.sqlite"
    assert work == Path("work") / "docs.e.com"
    # another doc set on the same host gets its own files
    out, work, archive = resolve_paths(parse_args(["https://docs.e.com/ruff/"]))
    assert archive == Path("archives") / "docs.e.com-ruff.sqlite"


def test_a_given_scope_names_the_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = parse_args(["https://wiki.python.org/moin/PythonBooks", "--scope",
                       "/moin/PythonBooks"])
    assert resolve_paths(args)[2].name == "wiki.python.org-moin-PythonBooks.sqlite"
    args = parse_args(["https://peps.python.org/", "--scope", "/"])
    assert resolve_paths(args)[2].name == "peps.python.org.sqlite"


def test_an_explicit_archive_names_the_other_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = parse_args([URL, "--archive", "archives/mine.sqlite"])
    out, work, archive = resolve_paths(args)
    assert (work, args.name) == (Path("work") / "mine", "mine")


def test_resolve_paths_overrides():
    out, work, archive = resolve_paths(parse_args(
        [URL, "--output", "x.pdf", "--work-dir", "wd", "--archive", "a.sqlite"]))
    assert (out, work, archive) == (Path("x.pdf"), Path("wd"), Path("a.sqlite"))


def test_commands_are_read_from_the_first_argument():
    assert parse_args(["sync", URL]).command == "sync"
    assert parse_args(["render", URL]).command == "render"
    assert parse_args([URL]).command == "run"
    assert parse_args(["sync", URL]).url == URL


STORED = SiteRow(URL, "vllm-sr.ai", "/docs/", ["/docs/a"], ["/docs/old/"],
                 "docusaurus")


def test_stored_settings_fill_what_the_command_left_out():
    args = parse_args([URL])
    apply_stored_settings(args, STORED)
    assert (args.scope, args.include, args.exclude, args.profile) == (
        "/docs/", ["/docs/a"], ["/docs/old/"], "docusaurus")
    args = parse_args([URL, "--exclude", "x", "--profile", "generic"])
    apply_stored_settings(args, STORED)
    assert (args.exclude, args.profile) == (["x"], "generic")
    apply_stored_settings(parse_args([URL]), None)  # nothing stored yet
    stored_css = SiteRow(URL, "vllm-sr.ai", "/docs/", [], [], "docusaurus",
                         hide_css="footer{}")
    args = parse_args([URL])
    apply_stored_settings(args, stored_css)
    assert args.hide_css == "footer{}"
    args = parse_args([URL, "--hide-css", "nav{}"])
    apply_stored_settings(args, stored_css)
    assert args.hide_css == "nav{}"


def test_a_different_scope_is_refused():
    with pytest.raises(ScopeMismatch, match="/docs/"):
        apply_stored_settings(parse_args([URL, "--scope", "/blog/"]), STORED)
    apply_stored_settings(parse_args([URL, "--scope", "docs"]), STORED)  # same scope


def test_a_start_url_outside_the_stored_scope_is_refused():
    with pytest.raises(ScopeMismatch, match="/docs/"):
        apply_stored_settings(parse_args(["https://vllm-sr.ai/blog/"]), STORED)
    args = parse_args(["https://vllm-sr.ai/docs/faq"])
    apply_stored_settings(args, STORED)
    assert args.scope == "/docs/"


def test_render_with_an_empty_archive_explains(tmp_path, capsys):
    path = tmp_path / "a.sqlite"
    code = main(["render", URL, "--archive", str(path)])
    assert code == 2
    assert "Run sync first" in capsys.readouterr().out
    assert not path.exists()


class FlowSpy:
    def __init__(self, monkeypatch, sync_code, render_code=0):
        self.calls = []
        monkeypatch.setattr("site_pdf.do_sync", self.sync)
        monkeypatch.setattr("site_pdf.do_render", self.render)
        self.sync_code, self.render_code = sync_code, render_code

    def sync(self, args, archive):
        self.calls.append("sync")
        return self.sync_code

    def render(self, args, archive, output, work_dir):
        self.calls.append("render")
        return self.render_code


def test_run_prints_after_a_sync_with_failed_pages(tmp_path, monkeypatch):
    spy = FlowSpy(monkeypatch, sync_code=1, render_code=0)
    assert main([URL, "--archive", str(tmp_path / "a.sqlite")]) == 1
    assert spy.calls == ["sync", "render"]


def test_run_stops_when_sync_cannot_start(tmp_path, monkeypatch):
    spy = FlowSpy(monkeypatch, sync_code=2)
    assert main([URL, "--archive", str(tmp_path / "a.sqlite")]) == 2
    assert spy.calls == ["sync"]


def test_sync_command_never_prints(tmp_path, monkeypatch):
    spy = FlowSpy(monkeypatch, sync_code=0)
    assert main(["sync", URL, "--archive", str(tmp_path / "a.sqlite")]) == 0
    assert spy.calls == ["sync"]


class FakeCapturer:
    def __init__(self):
        self.urls = []

    def visit(self, url, stored, **kwargs):
        self.urls.append(url)
        self.read_sidebar = kwargs.get("read_sidebar")
        return VisitResult("loaded", url)


def test_visit_start_begins_at_the_stored_fetch_url(tmp_path):
    with open_archive(tmp_path / "a.sqlite") as archive:
        page = archive.ensure_page(URL)
        archive.update_page(page.id, fetch_url="https://vllm-sr.ai/docs/intro/")
        cap = FakeCapturer()
        result = visit_start(cap, archive, parse_args([URL]))
    assert cap.urls == ["https://vllm-sr.ai/docs/intro/"]
    assert result.outcome == "loaded"


def test_resolve_site_uses_final_url_after_redirect():
    args = parse_args(["http://vllm-sr.ai/docs"])
    start = Fetched("https://www.vllm-sr.ai/docs/intro", 200, "text/html",
                    docusaurus_html())
    site = resolve_site(args, start)
    assert site.start_url == "https://www.vllm-sr.ai/docs/intro"
    assert site.profile is DOCUSAURUS
    assert site.scope.prefix == "/docs/"
    assert site.scope.allows("https://vllm-sr.ai/docs/faq")
    assert not site.scope.allows("https://vllm-sr.ai/docs/next/intro")
    assert not site.scope.allows("https://vllm-sr.ai/zh-Hans/docs/intro")


def test_resolve_site_keeps_folder_from_trailing_slash():
    args = parse_args(["https://quarto.example/notes/"])
    start = Fetched("https://quarto.example/notes/", 200, "text/html",
                    '<meta name="generator" content="quarto-1.9">'
                    '<a href="/notes/docker.html">Docker</a>')
    site = resolve_site(args, start)
    assert site.profile is QUARTO
    assert site.scope.prefix == "/notes/"
    assert site.start_url == "https://quarto.example/notes"


def test_resolve_site_page_with_trailing_slash_uses_parent_folder():
    args = parse_args(["https://vllm-sr.ai/docs/intro"])
    start = Fetched("https://vllm-sr.ai/docs/intro/", 200, "text/html",
                    docusaurus_html())
    assert resolve_site(args, start).scope.prefix == "/docs/"


def test_resolve_site_folder_redirect_with_pages_under_it():
    args = parse_args(["https://example.com/docs"])
    start = Fetched("https://example.com/docs/", 200, "text/html",
                    '<a href="/docs/a">A</a><a href="/docs/b">B</a>')
    assert resolve_site(args, start).scope.prefix == "/docs/"


def test_resolve_site_page_without_slash_uses_parent_folder():
    args = parse_args(["https://example.com/docs/intro"])
    start = Fetched("https://example.com/docs/intro", 200, "text/html",
                    '<a href="/docs/a">A</a>')
    assert resolve_site(args, start).scope.prefix == "/docs/"


def test_resolve_site_root_is_whole_host():
    args = parse_args(["https://example.com/"])
    start = Fetched("https://example.com/", 200, "text/html", '<a href="/a/b">A</a>')
    assert resolve_site(args, start).scope.prefix == "/"


def test_resolve_site_host_and_scheme_change_still_gives_parent():
    args = parse_args(["http://vllm-sr.ai/docs"])
    start = Fetched("https://www.vllm-sr.ai/docs/intro/", 200, "text/html",
                    docusaurus_html())
    assert resolve_site(args, start).scope.prefix == "/docs/"


def test_resolve_site_ignores_query_string():
    args = parse_args(["https://vllm-sr.ai/docs/intro/?x=1"])
    start = Fetched("https://vllm-sr.ai/docs/intro/?x=1", 200, "text/html",
                    docusaurus_html())
    assert resolve_site(args, start).scope.prefix == "/docs/"


def test_invalid_regex_is_refused_at_parse_time():
    with pytest.raises(SystemExit):
        parse_args([URL, "--exclude", "("])
    with pytest.raises(SystemExit):
        parse_args([URL, "--include", "["])


def test_resolve_site_overrides_scope_profile_and_filters():
    args = parse_args([URL, "--scope", "/", "--profile", "generic",
                       "--include", "/docs/", "--exclude", "/docs/faq"])
    site = resolve_site(args, Fetched(URL, 200, "text/html", docusaurus_html()))
    assert site.profile.name == "generic"
    assert site.scope.prefix == "/"
    assert site.scope.allows("https://vllm-sr.ai/docs/intro")
    assert not site.scope.allows("https://vllm-sr.ai/docs/faq")
    assert not site.scope.allows("https://vllm-sr.ai/blog/post")


def test_sidebar_hrefs_resolve_against_the_loaded_start_url():
    from site_pdf import Site, read_sidebar
    from sitepdf.urls import Scope
    html = ('<div id="quarto-sidebar"><ul><li class="sidebar-item">'
            '<div class="sidebar-item-container"><a href="intro.html">Intro</a>'
            '</div></li></ul></div>')
    start = VisitResult("loaded", "https://e.com/docs/guide/index.html",
                        sidebar_html=html)
    # the stored start key has index.html and the trailing slash removed
    site = Site("https://e.com/docs/guide", QUARTO, Scope("e.com", "/docs/"))
    nodes = read_sidebar(site, start)
    assert [n.url for n in nodes] == ["https://e.com/docs/guide/intro.html"]


def test_workers_must_be_at_least_one():
    assert parse_args([URL, "--workers", "1"]).workers == 1
    with pytest.raises(SystemExit):
        parse_args([URL, "--workers", "0"])


def test_render_mode_options_are_parsed():
    args = parse_args([URL, "--as-of", "2026-09-12", "--include-deleted"])
    assert args.as_of.iso == "2026-09-12T23:59:59+00:00"
    assert args.include_deleted is True
    assert parse_args([URL, "--since", "2026-09-12"]).since.iso == (
        "2026-09-12T00:00:00+00:00")
    assert parse_args([URL, "--since", "last"]).since == "last"


@pytest.mark.parametrize("argv", [
    [URL, "--as-of", "soon"],
    [URL, "--since", "2026-02-30"],
    [URL, "--as-of", "2026-09-12", "--since", "2026-09-01"],
])
def test_bad_render_mode_options_are_refused(argv):
    with pytest.raises(SystemExit):
        parse_args(argv)


def make_pdf(path, text="page"):
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(40):  # enough content to clear verify_pdf's 1024-byte floor
        page.insert_text((72, 72 + i * 14), f"{text} line {i} {'x' * (i % 7)}")
    doc.save(str(path))
    doc.close()


@contextmanager
def fake_worker(path, **settings):
    def render(version, out_path):
        make_pdf(out_path, version.title)
        return []
    yield render


def seed(path):
    """One page captured on 2026-09-10 by a sync that started then."""
    with open_archive(path) as a:
        a.save_site(SiteRow(URL, "vllm-sr.ai", "/docs/", [], [], "docusaurus"))
        run = a.start_run("sync")
        page = a.ensure_page(URL)
        a.save_capture(page.id, run, html=b"<html><body><h1>Intro</h1></body></html>",
                       content_hash="h", final_url=URL, title="Intro", files=[])
        a.save_outline(run, [OutlineRow(1, "Intro", URL, True)])
        a.finish_run(run, "done", {})
        a.db.execute("UPDATE page_version SET captured_at='2026-09-10T00:00:00+00:00'")
        a.db.execute("UPDATE run SET started_at='2026-09-10T00:00:00+00:00'")
        a.db.commit()


def render_runs(path):
    with open_archive(path) as a:
        return [r["status"] for r in a.db.execute(
            "SELECT status FROM run WHERE kind='render' ORDER BY id")]


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sitepdf.replay.replay_worker", fake_worker)
    path = tmp_path / "a.sqlite"
    seed(path)
    return path


def render(path, *extra):
    return main(["render", URL, "--archive", str(path), "--work-dir", "work", *extra])


def test_printing_hides_cookie_notices_for_every_profile(seeded, monkeypatch):
    seen = {}

    @contextmanager
    def recording_worker(path, **settings):
        seen.update(settings)
        with fake_worker(path, **settings) as render_page:
            yield render_page

    monkeypatch.setattr("sitepdf.replay.replay_worker", recording_worker)
    assert render(seeded, "--hide-css", ".mine{}") == 0
    css = seen["hide_css"]
    assert "#onetrust-consent-sdk" in css and "[data-testid=cookies-dialog]" in css
    assert "#transcend-consent-manager" in css  # drawn in a closed shadow root
    assert "pre-wrap" in css  # long code lines wrap instead of being cut off
    assert ".mine{}" in css  # the command's own CSS still applies


def test_printing_uses_the_sites_saved_css(seeded, monkeypatch):
    with open_archive(seeded) as a:
        row = a.get_site()
        row.hide_css = ".site-footer { display: none }"
        a.save_site(row)
    seen = {}

    @contextmanager
    def recording_worker(path, **settings):
        seen.update(settings)
        with fake_worker(path, **settings) as render_page:
            yield render_page

    monkeypatch.setattr("sitepdf.replay.replay_worker", recording_worker)
    assert render(seeded) == 0
    assert ".site-footer { display: none }" in seen["hide_css"]
    assert render(seeded, "--hide-css", ".other{}", "--force") == 0
    assert ".other{}" in seen["hide_css"]  # the command's CSS replaces the saved one
    assert ".site-footer" not in seen["hide_css"]


def test_render_names_the_file_for_the_mode_and_records_the_run(seeded, tmp_path):
    assert render(seeded) == 0
    assert (tmp_path / "a.pdf").exists()
    assert render(seeded, "--since", "2026-09-01") == 0
    assert (tmp_path / "a-since-2026-09-01.pdf").exists()
    assert render(seeded, "--as-of", "2026-09-10") == 0
    assert (tmp_path / "a-asof-2026-09-10.pdf").exists()
    assert render_runs(seeded) == ["done", "done", "done"]


def add_page(archive, url, html=b"<html><body><h1>x</h1></body></html>"):
    run = archive.start_run("sync")
    page = archive.ensure_page(url)
    archive.save_capture(page.id, run, html=html + url.encode(), content_hash=url,
                         final_url=url, title=url, files=[])
    archive.finish_run(run, "done", {})


def test_purge_deletes_pages_the_rules_exclude(seeded, capsys):
    old = "https://vllm-sr.ai/docs/old/x"
    with open_archive(seeded) as a:
        row = a.get_site()
        row.excludes = ["/docs/old/"]
        a.save_site(row)
        add_page(a, old)
        a.save_outline(a.last_run("sync"), [OutlineRow(1, "X", old, False)])
    assert main(["purge", URL, "--archive", str(seeded), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert old in out and "1 page" in out
    with open_archive(seeded) as a:
        assert a.get_page(old) is not None  # a dry run changes nothing
    assert main(["purge", URL, "--archive", str(seeded)]) == 0
    with open_archive(seeded) as a:
        assert a.get_page(old) is None
        assert a.get_page(URL) is not None  # pages in scope stay
        assert a.db.execute("SELECT COUNT(*) FROM page_version").fetchone()[0] == 1
        assert a.db.execute("SELECT COUNT(*) FROM outline_entry WHERE url=?",
                            (old,)).fetchone()[0] == 0
        blobs = a.db.execute("SELECT COUNT(*) FROM blob").fetchone()[0]
        assert blobs == 1  # the purged page's HTML is gone too


def test_purge_with_nothing_to_remove(seeded, capsys):
    assert main(["purge", URL, "--archive", str(seeded)]) == 0
    assert "Nothing to purge" in capsys.readouterr().out


def test_output_in_a_new_folder_is_created(seeded, tmp_path):
    assert render(seeded, "--output", "new/sub/out.pdf") == 0
    assert (tmp_path / "new" / "sub" / "out.pdf").exists()


def test_since_titles_are_marked(seeded, tmp_path):
    assert render(seeded, "--since", "2026-09-01", "--output", "s.pdf") == 0
    with pymupdf.open(str(tmp_path / "s.pdf")) as doc:
        assert [t[1] for t in doc.get_toc()] == ["[new] Intro"]


def test_since_with_no_changes_writes_nothing(seeded, tmp_path, capsys):
    assert render(seeded, "--since", "2026-09-11") == 0
    assert "No pages changed since 2026-09-11" in capsys.readouterr().out
    assert not (tmp_path / "a-since-2026-09-11.pdf").exists()


def test_as_of_before_the_first_sync_explains(seeded, capsys):
    assert render(seeded, "--as-of", "2026-09-01") == 2
    assert "Nothing was archived on or before 2026-09-01" in capsys.readouterr().out


def test_since_last_without_an_earlier_render_explains(seeded, capsys):
    assert render(seeded, "--since", "last") == 2
    assert "no earlier PDF" in capsys.readouterr().out


def test_since_last_uses_the_previous_render(seeded, tmp_path, capsys):
    assert render(seeded) == 0
    capsys.readouterr()
    # the page was captured before that render started, so nothing is new
    assert render(seeded, "--since", "last") == 0
    assert "No pages changed since" in capsys.readouterr().out


def test_a_limited_render_is_not_the_last_pdf(seeded, capsys):
    assert render(seeded, "--limit", "1") == 0
    assert render_runs(seeded) == ["partial"]
    assert render(seeded, "--since", "last") == 2
    assert "no earlier PDF" in capsys.readouterr().out


def seed_second_page(path):
    url = URL.rstrip("/") + "/second"
    with open_archive(path) as a:
        run = a.start_run("sync")
        page = a.ensure_page(url)
        a.save_capture(page.id, run, html=b"<html><body><h1>Second</h1></body></html>",
                       content_hash="h2", final_url=url, title="Second", files=[])
        a.save_outline(run, [OutlineRow(1, "Intro", URL, True),
                             OutlineRow(1, "Second", url, True)])
        a.finish_run(run, "done", {})
        a.db.execute("UPDATE page_version SET captured_at='2026-09-10T00:00:00+00:00'")
        a.db.execute("UPDATE run SET started_at='2026-09-10T00:00:00+00:00'")
        a.db.commit()


def test_a_render_with_failed_pages_is_partial_and_not_the_last_pdf(
        seeded, tmp_path, monkeypatch, capsys):
    seed_second_page(seeded)

    @contextmanager
    def flaky_worker(path, **settings):
        def render(version, out_path):
            if version.title == "Second":
                raise RuntimeError("boom")
            make_pdf(out_path, version.title)
            return []
        yield render

    monkeypatch.setattr("sitepdf.replay.replay_worker", flaky_worker)
    assert render(seeded) == 1
    assert (tmp_path / "a.pdf").exists()
    assert render_runs(seeded) == ["partial"]
    capsys.readouterr()
    assert render(seeded, "--since", "last") == 2
    assert "no earlier PDF" in capsys.readouterr().out


def test_since_last_ignores_as_of_renders(seeded, tmp_path, capsys):
    assert render(seeded) == 0
    # the live render happened before the page was captured, so the page is new to it
    with open_archive(seeded) as a:
        a.db.execute("UPDATE run SET started_at='2026-09-09T00:00:00+00:00' "
                     "WHERE kind='render'")
        a.db.commit()
    assert render(seeded, "--as-of", "2026-09-10") == 0
    capsys.readouterr()
    # compared with the as-of render (which started later) nothing would be new
    assert render(seeded, "--since", "last") == 0
    assert "No pages changed since" not in capsys.readouterr().out
    assert list(tmp_path.glob("a-since-2026-09-09*.pdf"))


def test_missing_links_report(capsys):
    from site_pdf import print_missing_links
    print_missing_links([], verbose=False)
    assert capsys.readouterr().out == ""
    print_missing_links(["https://e.com/docs/x", "https://e.com/docs/y"], verbose=False)
    assert capsys.readouterr().out == (
        "  2 links point to pages on this site that are not in the PDF; "
        "--verbose lists them\n")
    print_missing_links(["https://e.com/docs/x"], verbose=True)
    assert capsys.readouterr().out == (
        "  1 link points to a page on this site that is not in the PDF:\n"
        "    https://e.com/docs/x\n")


def test_consent_option_defaults_to_reject_and_checks_its_value():
    assert parse_args(["https://e.com/docs/"]).consent == "reject"
    assert parse_args(["render", "https://e.com/docs/", "--consent", "hide"]).consent == "hide"
    with pytest.raises(SystemExit):
        parse_args(["https://e.com/docs/", "--consent", "maybe"])


def test_a_url_list_file_sets_the_start_page_rules_and_names(tmp_path):
    from site_pdf import apply_url_list
    pages = tmp_path / "reading.txt"
    pages.write_text("https://e.com/docs/b  Second\n## Group\nhttps://e.com/docs/a\n",
                     encoding="utf-8")
    args = parse_args(["sync", str(pages)])
    apply_url_list(args)
    assert args.url == "https://e.com/docs/b"
    assert args.url_list == [("https://e.com/docs/b", "Second"), ("https://e.com/docs/a", "")]
    assert [(n.title, n.url) for n in args.url_outline] == [
        ("Second", "https://e.com/docs/b"), ("Group", None)]
    # the whole site is in scope, so a listed page can give way to its canonical page
    assert args.scope == "/" and args.include == []
    assert args.archive == str(Path("archives") / "reading.sqlite")


def test_a_list_ignores_include_rules_saved_by_an_older_list_run(tmp_path):
    from site_pdf import apply_url_list
    pages = tmp_path / "reading.txt"
    pages.write_text("https://e.com/docs/b\n", encoding="utf-8")
    args = parse_args(["sync", str(pages)])
    apply_url_list(args)
    row = SiteRow(start_url="https://e.com/docs/b", host="e.com", scope_prefix="/",
                  includes=[r"^https?://[^/]+/docs/b$"], excludes=[], profile="generic")
    apply_stored_settings(args, row)
    assert args.include == []


def test_a_plain_url_is_not_a_list():
    from site_pdf import apply_url_list
    args = parse_args(["sync", "https://e.com/docs/"])
    apply_url_list(args)
    assert args.url_list is None and args.archive is None


def test_a_url_list_start_visit_does_not_read_the_sidebar(tmp_path):
    # on Wikipedia, the MediaWiki profile's page list would ask the API for
    # 50,000 titles that a list never uses
    from site_pdf import apply_url_list
    pages = tmp_path / "cs.txt"
    pages.write_text("https://en.wikipedia.org/wiki/Algorithm\n", encoding="utf-8")
    args = parse_args(["sync", str(pages)])
    apply_url_list(args)
    cap = FakeCapturer()
    with open_archive(tmp_path / "a.sqlite") as archive:
        visit_start(cap, archive, args)
    assert cap.read_sidebar is False
    cap = FakeCapturer()
    with open_archive(tmp_path / "b.sqlite") as archive:
        plain = parse_args([URL])
        apply_url_list(plain)
        visit_start(cap, archive, plain)
    assert cap.read_sidebar is True


def test_make_list_command(tmp_path, monkeypatch, capsys):
    import sitepdf.listmaker as listmaker
    monkeypatch.chdir(tmp_path)
    page = "https://e.com/docs/outline"
    html = ('<html><body><main><h2>Basics</h2><a href="/docs/a">A</a>'
            '<a href="/docs/b">B</a></main></body></html>')
    monkeypatch.setattr(listmaker, "fetch_pages",
                        lambda urls, delay=3.0, jitter=0.5: ((u, u, html) for u in urls))
    (tmp_path / "docs.toml").write_text(f'[[source]]\npage = "{page}"\n', encoding="utf-8")
    assert main(["make-list", "docs.toml"]) == 0
    out = capsys.readouterr().out
    assert "3 pages" in out and "docs.txt" in out and "python site_pdf.py docs.txt" in out
    assert (tmp_path / "docs.txt").is_file()


def test_make_list_with_a_bad_recipe_says_why(tmp_path, capsys):
    (tmp_path / "bad.toml").write_text('output = "x.txt"\n', encoding="utf-8")
    assert main(["make-list", str(tmp_path / "bad.toml")]) == 2
    assert "no [[source]]" in capsys.readouterr().out


def test_make_list_waits_with_jitter_between_source_pages(tmp_path, monkeypatch):
    import sitepdf.listmaker as listmaker
    monkeypatch.chdir(tmp_path)
    seen = {}

    def fetch(urls, delay=3.0, jitter=0.5):
        seen.update(delay=delay, jitter=jitter)
        return ((u, u, "<html><body><a href='/x'>x</a></body></html>") for u in urls)

    monkeypatch.setattr(listmaker, "fetch_pages", fetch)
    (tmp_path / "d.toml").write_text('[[source]]\npage = "https://e.com/a"\n', encoding="utf-8")
    assert main(["make-list", "d.toml"]) == 0
    assert seen == {"delay": 3.0, "jitter": 0.5}
    assert main(["make-list", "d.toml", "--delay", "5", "--jitter", "0.2"]) == 0
    assert seen == {"delay": 5.0, "jitter": 0.2}


def test_make_list_new_flag_prints_first_hint(tmp_path, monkeypatch, capsys):
    import sitepdf.listmaker as listmaker
    monkeypatch.chdir(tmp_path)
    page = "https://e.com/blog"
    html = ['<html><body><a href="/blog/a">A</a></body></html>']
    monkeypatch.setattr(listmaker, "fetch_pages",
                        lambda urls, delay=3.0, jitter=0.5: ((u, u, html[0]) for u in urls))
    (tmp_path / "blog.toml").write_text(
        f'[[source]]\npage = "{page}"\ngroup = "Blog"\ninclude_page = false\n',
        encoding="utf-8")
    assert main(["make-list", "blog.toml"]) == 0
    capsys.readouterr()

    html[0] = '<html><body><a href="/blog/b">B</a><a href="/blog/a">A</a></body></html>'
    assert main(["make-list", "blog.toml", "--new"]) == 0
    out = capsys.readouterr().out
    assert "Added 1 new pages to blog.txt (2 in all)." in out
    assert "python site_pdf.py blog.txt --first 1" in out

    # second --new finds nothing and omits the --first hint
    assert main(["make-list", "blog.toml", "--new"]) == 0
    out = capsys.readouterr().out
    assert "Added 0 new pages to blog.txt (2 in all)." in out
    assert "--first" not in out


def test_max_image_width_flag_and_file_like_listed_pages(tmp_path):
    from site_pdf import apply_url_list, site_scope
    from sitepdf.archive import SiteRow
    from sitepdf.profiles import GENERIC

    assert parse_args([URL]).max_image_width == 2000
    assert parse_args(["render", URL, "--max-image-width", "0"]).max_image_width == 0
    assert parse_args(["render", URL, "--max-image-width", "1200"]).max_image_width == 1200

    md = "https://github.com/org/repo/blob/main/docs/build.md"
    lst = tmp_path / "docs.txt"
    lst.write_text(f"{md}\n", encoding="utf-8")
    args = parse_args([str(lst)])
    apply_url_list(args)
    site = resolve_site(args, Fetched(md, 200, "text/html", "<html></html>"))
    assert site.scope.allows(md)
    assert not site.scope.allows("https://github.com/org/repo/blob/main/docs/other.md")

    with open_archive(tmp_path / "a.sqlite") as archive:
        row = SiteRow(md, "github.com", "/", [], [], "generic")
        archive.save_site(row)
        archive.ensure_page(md)
        scope = site_scope(archive, row, GENERIC)
        assert scope.allows(md)
        assert not scope.allows("https://github.com/org/repo/blob/main/docs/other.md")


def test_reload_refuses_a_bad_pattern(capsys):
    with pytest.raises(SystemExit):
        parse_args(["sync", "https://e.com/docs/", "--reload", "("])


def test_only_and_first_choose_the_pages_a_sync_visits(tmp_path):
    from site_pdf import apply_url_list, only_rule
    path = tmp_path / "blog.txt"
    path.write_text("https://e.com/blog/new\nhttps://e.com/blog/mid\nhttps://e.com/blog/old\n",
                    encoding="utf-8")
    args = parse_args([str(path), "--first", "2", "--only", "/old$"])
    apply_url_list(args)
    rule = only_rule(args, None)
    assert rule("https://e.com/blog/new") and rule("https://e.com/blog/mid")
    assert rule("https://e.com/blog/old")           # by --only
    assert not rule("https://e.com/blog/older")
    plain = parse_args([str(path)])
    apply_url_list(plain)
    assert only_rule(plain, None) is None


def test_missing_chooses_only_pages_the_archive_does_not_hold(tmp_path):
    from site_pdf import only_rule
    from sitepdf.archive import open_archive
    with open_archive(tmp_path / "s.sqlite") as archive:
        run = archive.start_run("sync")
        stored = archive.ensure_page("https://e.com/docs/stored")
        archive.save_capture(stored.id, run, html=b"<html></html>", content_hash="h",
                             final_url="https://e.com/docs/stored", title="S", files=[])
        archive.ensure_page("https://e.com/docs/known-but-never-loaded")
        rule = only_rule(parse_args(["sync", "https://e.com/docs/", "--missing"]), archive)
        assert not rule("https://e.com/docs/stored")
        assert rule("https://e.com/docs/known-but-never-loaded")
        assert rule("https://e.com/docs/never-seen")


def test_missing_counts_a_page_stored_under_another_address_as_stored(tmp_path):
    # a redirect title, or a title the site spells with %27, was downloaded
    # again on every --missing run
    from site_pdf import only_rule
    from sitepdf.archive import open_archive
    with open_archive(tmp_path / "s.sqlite") as archive:
        run = archive.start_run("sync")
        stored = archive.ensure_page("https://e.com/wiki/Grey%27s_raid")
        archive.save_capture(stored.id, run, html=b"<html></html>", content_hash="h",
                             final_url="https://e.com/wiki/Grey%27s_raid", title="G", files=[])
        archive.save_alias("https://e.com/wiki/Grey's_raid", "https://e.com/wiki/Grey%27s_raid")
        archive.save_alias("https://e.com/wiki/Lost", "https://e.com/wiki/Never_loaded")
        archive.save_alias("https://e.com/wiki/A", "https://e.com/wiki/B")
        archive.save_alias("https://e.com/wiki/B", "https://e.com/wiki/A")
        rule = only_rule(parse_args(["sync", "https://e.com/wiki/", "--missing"]), archive)
        assert not rule("https://e.com/wiki/Grey's_raid")
        assert rule("https://e.com/wiki/Lost")     # its target was never stored
        assert rule("https://e.com/wiki/A")        # a loop of addresses ends


def test_a_refused_start_page_is_tried_again_after_a_wait():
    from site_pdf import START_WAITS, start_wait
    from sitepdf.capture import VisitResult
    refused = VisitResult("error", URL, error="HTTP 429", retry_after=10.0)
    assert start_wait(refused, 0) == START_WAITS[0]      # longer than the 10 s asked for
    assert start_wait(refused, 1) == START_WAITS[1]
    assert start_wait(VisitResult("error", URL, error="HTTP 429"), 0) == START_WAITS[0]
    asked = VisitResult("error", URL, error="HTTP 503", retry_after=900.0)
    assert start_wait(asked, 0) == 600.0                 # never more than 10 minutes
    assert start_wait(refused, len(START_WAITS)) is None  # gives up in the end
    assert start_wait(VisitResult("error", URL, error="HTTP 500"), 0) is None
    assert start_wait(VisitResult("loaded", URL), 0) is None


def test_split_year_writes_one_pdf_per_publication_year(tmp_path, monkeypatch, capsys):
    """Printing is replaced by fake_worker, which writes a one-page PDF per page;
    the archive, the split and the merged PDFs are real."""
    import pymupdf
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sitepdf.replay.replay_worker", fake_worker)
    path = tmp_path / "a.sqlite"
    dated = '<html><head><script type="application/ld+json">{{"datePublished": "{}"}}</script></head><body><h1>{}</h1></body></html>'
    pages = [("new", dated.format("2026-03-01T00:00:00Z", "New")),
             ("old", dated.format("2025-11-30T00:00:00Z", "Old")),
             ("newer", dated.format("2026-05-01T00:00:00Z", "Newer")),
             ("plain", "<html><body><h1>Plain</h1></body></html>")]
    with open_archive(path) as a:
        a.save_site(SiteRow(URL, "vllm-sr.ai", "/docs/", [], [], "docusaurus"))
        run = a.start_run("sync")
        rows = [OutlineRow(1, "Blog", None, True)]
        for name, html in pages:
            url = URL.rstrip("/") + "/" + name
            page = a.ensure_page(url)
            a.save_capture(page.id, run, html=html.encode(), content_hash=name,
                           final_url=url, title=name.title(), files=[])
            rows.append(OutlineRow(2, name.title(), url, True))
        a.save_outline(run, rows)
        a.finish_run(run, "done", {})
    assert render(path, "--split", "year", "--output", "blog.pdf") == 0
    assert not (tmp_path / "blog.pdf").exists()

    def bookmarks(name):
        with pymupdf.open(str(tmp_path / name)) as doc:
            return doc.page_count, [title for _, title, _ in doc.get_toc()]

    assert bookmarks("blog-2026.pdf") == (2, ["Blog", "New", "Newer"])
    assert bookmarks("blog-2025.pdf") == (1, ["Blog", "Old"])
    assert bookmarks("blog-undated.pdf") == (1, ["Blog", "Plain"])
    out = capsys.readouterr().out
    assert "blog-2026.pdf: 2 pages" in out


def test_volume_size_writes_the_volumes_and_an_index(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sitepdf.replay.replay_worker", fake_worker)
    path = tmp_path / "a.sqlite"
    with open_archive(path) as a:
        a.save_site(SiteRow(URL, "vllm-sr.ai", "/docs/", [], [], "docusaurus"))
        run = a.start_run("sync")
        url = URL.rstrip("/") + "/one"
        page = a.ensure_page(url)
        a.save_capture(page.id, run, html=b"<html></html>", content_hash="h",
                       final_url=url, title="One", files=[])
        a.save_outline(run, [OutlineRow(1, "One", url, True)])
        a.finish_run(run, "done", {})
    assert render(path, "--volume-size", "100", "--output", "w.pdf") == 0
    assert (tmp_path / "w-vol01.pdf").exists() and (tmp_path / "w-index.pdf").exists()
    assert not (tmp_path / "w.pdf").exists()
    assert "w-vol01.pdf: 1 pages" in capsys.readouterr().out


def test_run_info_never_holds_the_user_agent_text():
    import sitepdf
    from site_pdf import run_info
    args = parse_args(["sync", "https://e.com/", "--user-agent", "Bot/1 (me@example.org)"])
    assert run_info(args, "140.0") == {
        "tool": f"sitepdf {sitepdf.__version__}", "browser": "Chromium 140.0",
        "plain_headers": False, "custom_user_agent": True}
    plain = parse_args(["sync", "https://e.com/", "--plain-headers"])
    assert run_info(plain, "")["custom_user_agent"] is False
    assert run_info(plain, "")["plain_headers"] is True


def test_a_redirect_of_the_start_page_is_kept(tmp_path):
    class Redirecting(FakeCapturer):
        def visit(self, url, stored, **kwargs):
            self.urls.append(url)
            if url == "http://e.com/docs":
                return VisitResult("redirect", url, status=301,
                                   redirect_to="https://e.com/docs/",
                                   redirect_status=301,
                                   redirect_headers=[["location", "https://e.com/docs/"]])
            return VisitResult("loaded", url)

    with open_archive(tmp_path / "a.sqlite") as archive:
        result = visit_start(Redirecting(), archive, parse_args(["http://e.com/docs"]))
        assert result.outcome == "loaded"
        assert [(r.request_url, r.target, r.status_code) for r in archive.redirects()] == [
            ("http://e.com/docs", "https://e.com/docs/", 301)]


def exported_archive(tmp_path, monkeypatch):
    from tests.interchange_fixture import make_archive
    monkeypatch.chdir(tmp_path)
    make_archive(tmp_path / "archives" / "e.sqlite")
    return ["https://e.com/docs/", "--archive", "archives/e.sqlite"]


def test_export_writes_a_wacz_named_after_the_archive(tmp_path, monkeypatch, capsys):
    import zipfile
    where = exported_archive(tmp_path, monkeypatch)
    assert main(["export", *where]) == 0
    assert zipfile.is_zipfile(tmp_path / "e.wacz")
    out = capsys.readouterr().out
    assert "Wrote e.wacz: 5 page versions, 4 files, 1 redirects, " in out
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob(".export-*"))
    names = zipfile.ZipFile(tmp_path / "e.wacz").namelist()
    assert "sitepdf/site.json" in names and "indexes/index.cdx" in names
    import json
    package = json.loads(zipfile.ZipFile(tmp_path / "e.wacz").read("datapackage.json"))
    assert package["title"] == "e" and package["mainPageUrl"] == "https://e.com/docs/a"
    assert package["mainPageDate"] == "2026-11-08T10:00:00Z"
    assert package["software"].startswith("sitepdf ")


def test_export_latest_and_output(tmp_path, monkeypatch):
    import zipfile
    where = exported_archive(tmp_path, monkeypatch)
    assert main(["export", *where, "--latest", "--output", "out/now.wacz"]) == 0
    z = zipfile.ZipFile(tmp_path / "out" / "now.wacz")
    assert len(z.read("pages/pages.jsonl").splitlines()) == 1 + 3
    assert b'"latest": true' in z.read("sitepdf/site.json")


def test_export_without_an_archive_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["export", "https://e.com/docs/"]) == 2
    assert "Run sync first" in capsys.readouterr().out
    assert not (tmp_path / "archives").exists()


def test_a_failed_export_leaves_the_old_file_alone(tmp_path, monkeypatch):
    where = exported_archive(tmp_path, monkeypatch)
    (tmp_path / "e.wacz").write_bytes(b"old")
    with sqlite3.connect(tmp_path / "archives" / "e.sqlite") as db:
        db.execute("UPDATE blob SET data=x'00' WHERE encoding='zlib'")
    with pytest.raises(Exception):
        main(["export", *where])
    assert (tmp_path / "e.wacz").read_bytes() == b"old"
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob(".export-*"))


def test_export_of_an_archive_without_page_versions_writes_nothing(tmp_path, monkeypatch, capsys):
    where = exported_archive(tmp_path, monkeypatch)
    with sqlite3.connect(tmp_path / "archives" / "e.sqlite") as db:
        db.execute("DELETE FROM page_version_asset")
        db.execute("DELETE FROM page_version")
    assert main(["export", *where]) == 0
    assert "No pages to export" in capsys.readouterr().out
    assert not (tmp_path / "e.wacz").exists() and not list(tmp_path.glob(".export-*"))


def test_the_main_page_of_an_export_is_a_page_in_it(tmp_path, monkeypatch):
    import json
    import zipfile
    where = exported_archive(tmp_path, monkeypatch)
    with sqlite3.connect(tmp_path / "archives" / "e.sqlite") as db:
        db.execute("UPDATE page SET status='deleted' WHERE url='https://e.com/docs/a'")
    assert main(["export", *where, "--latest"]) == 0
    z = zipfile.ZipFile(tmp_path / "e.wacz")
    package = json.loads(z.read("datapackage.json"))
    pages = [json.loads(line) for line in z.read("pages/pages.jsonl").splitlines()[1:]]
    assert (package["mainPageUrl"], package["mainPageDate"]) in {(p["url"], p["ts"]) for p in pages}
    assert "https://e.com/docs/a" not in {p["url"] for p in pages}


# --- import ------------------------------------------------------------------

D1 = "2026-11-01T10:00:00Z"


def HTML(title):
    return f"<html><head><title>{title}</title></head><body><h1>{title}</h1></body></html>".encode()


@pytest.fixture
def cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def rendered(monkeypatch):
    import site_pdf
    calls = []

    def fake(args, archive, output, work_dir):
        calls.append(1)
        return 0

    monkeypatch.setattr(site_pdf, "do_render", fake)
    return calls


def one_page(path):
    from tests.warc_fixture import write_warc
    write_warc(path, [dict(url="https://e.com/a", date=D1, body=HTML("A"))])


def test_import_makes_an_archive_named_after_the_file(cwd, capsys):
    one_page(cwd / "talks.warc.gz")
    assert main(["import", "talks.warc.gz"]) == 0
    assert (cwd / "archives" / "talks.sqlite").exists()
    assert [p.name for p in (cwd / "archives").iterdir()] == ["talks.sqlite"]
    assert "Imported talks.warc.gz: 1 pages (1 versions), 0 files" in capsys.readouterr().out
    with open_archive(cwd / "archives" / "talks.sqlite") as archive:
        info = archive.run_info(archive.last_run("import"))
        assert info["file"] == "talks.warc.gz" and info["foreign"] is True
        assert info["size"] == (cwd / "talks.warc.gz").stat().st_size
        assert info["mtime"] == int((cwd / "talks.warc.gz").stat().st_mtime)


def test_import_twice_is_refused(cwd, capsys):
    one_page(cwd / "t.warc.gz")
    assert main(["import", "t.warc.gz"]) == 0
    assert main(["import", "t.warc.gz"]) == 2
    assert "already exists" in capsys.readouterr().out


def test_import_needs_a_file(cwd, capsys):
    assert main(["import", "https://e.com/docs/"]) == 2
    assert "import needs a .wacz, .warc, .warc.gz or .zim file" in capsys.readouterr().out
    assert main(["import", "nowhere.warc"]) == 2
    assert "nowhere.warc does not exist" in capsys.readouterr().out
    assert not (cwd / "archives").exists()


def test_a_file_argument_imports_once_then_only_renders(cwd, rendered):
    one_page(cwd / "t.warc.gz")
    assert main(["t.warc.gz"]) == 0 and rendered == [1]
    assert main(["t.warc.gz"]) == 0 and rendered == [1, 1]
    with open_archive(cwd / "archives" / "t.sqlite") as archive:
        assert archive.db.execute("SELECT count(*) FROM run WHERE kind='import'").fetchone()[0] == 1


def test_a_changed_file_is_not_rendered_from_the_old_import(cwd, rendered, capsys):
    from tests.warc_fixture import write_warc
    one_page(cwd / "t.warc.gz")
    assert main(["t.warc.gz"]) == 0
    write_warc(cwd / "t.warc.gz", [dict(url="https://e.com/a", date=D1, body=HTML("A")),
                                   dict(url="https://e.com/b", date=D1, body=HTML("B"))])
    assert main(["t.warc.gz"]) == 2 and rendered == [1]
    assert "has changed since it was imported" in capsys.readouterr().out
    assert main(["render", "t.warc.gz"]) == 0 and rendered == [1, 1]   # render prints what is stored


def test_a_bad_file_leaves_no_archive(cwd, capsys):
    (cwd / "junk.wacz").write_bytes(b"not a zip")
    assert main(["import", "junk.wacz"]) == 2
    assert "junk.wacz" in capsys.readouterr().out
    assert not (cwd / "archives").exists() or not list((cwd / "archives").iterdir())


def test_a_truncated_file_leaves_no_archive(cwd, capsys):
    import os
    from tests.warc_fixture import write_warc
    write_warc(cwd / "a.warc.gz", [dict(url="https://e.com/a", date=D1, body=HTML("A")),
                                   dict(url="https://e.com/r.bin", date=D1, body=os.urandom(5000))])
    data = (cwd / "a.warc.gz").read_bytes()
    (cwd / "cut.warc.gz").write_bytes(data[: len(data) - 2000])
    assert main(["import", "cut.warc.gz"]) == 2
    assert "cut.warc.gz ends early" in capsys.readouterr().out
    assert not (cwd / "archives").exists() or not list((cwd / "archives").iterdir())


def test_no_html_leaves_no_archive(cwd, capsys):
    from tests.warc_fixture import write_warc
    write_warc(cwd / "c.warc.gz", [dict(url="https://e.com/s.css", date=D1, body=b"h1{}",
                                        headers=[("Content-Type", "text/css")])])
    assert main(["import", "c.warc.gz"]) == 2
    assert "holds no HTML pages" in capsys.readouterr().out
    assert not (cwd / "archives").exists()


def test_an_unexpected_failure_leaves_no_archive(cwd, monkeypatch):
    import site_pdf
    one_page(cwd / "t.warc.gz")

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(site_pdf, "import_foreign", boom)
    with pytest.raises(RuntimeError):
        main(["import", "t.warc.gz"])
    assert not (cwd / "archives").exists()
    (cwd / "archives").mkdir()
    (cwd / "archives" / "other.sqlite").write_bytes(b"")
    with pytest.raises(RuntimeError):
        main(["import", "t.warc.gz"])
    assert [p.name for p in (cwd / "archives").iterdir()] == ["other.sqlite"]


def test_pages_option_sets_pages_and_groups(cwd):
    from tests.warc_fixture import write_warc
    write_warc(cwd / "t.warc.gz", [dict(url=f"https://e.com/{n}", date=D1, body=HTML(n)) for n in "abc"])
    (cwd / "pick.txt").write_text("## Part one\nhttps://e.com/c\nhttps://e.com/a  First\n", encoding="utf-8")
    assert main(["import", "t.warc.gz", "--pages", "pick.txt"]) == 0
    with open_archive(cwd / "archives" / "t.sqlite") as archive:
        rows = archive.outline(archive.last_run("sync"))
        assert [(r.level, r.title, r.url) for r in rows] == [
            (1, "Part one", None), (2, "c", "https://e.com/c"), (2, "First", "https://e.com/a")]
        assert len(archive.pages_with_status("current")) == 2


def test_import_reports_what_it_left_out(cwd, capsys):
    from tests.warc_fixture import write_warc
    write_warc(cwd / "t.warc.gz", [
        dict(url="https://e.com/a", date=D1, body=HTML("A")),
        dict(url="https://e.com/api", date=D1, method="POST", body=b"{}"),
        dict(url="https://e.com/big.bin", date=D1, body=b"x" * 3_000_000,
             headers=[("Content-Type", "application/octet-stream")]),
        dict(url="https://e.com/x.png", date=D1, type="revisit", refers=("https://e.com/no.png", D1))])
    assert main(["import", "t.warc.gz", "--max-asset-size", "1"]) == 0
    out = capsys.readouterr().out
    assert "1 files were larger than --max-asset-size and were not stored" in out
    assert "1 responses were skipped" in out and "1 revisit records" in out


def test_our_own_export_is_restored_not_imported_as_foreign(cwd, capsys):
    from tests.interchange_fixture import make_archive
    make_archive(cwd / "archives" / "e.sqlite")
    assert main(["export", "https://e.com/docs/", "--archive", "archives/e.sqlite", "--output", "copy.wacz"]) == 0
    assert main(["import", "copy.wacz"]) == 0
    assert "Imported copy.wacz: 4 pages (5 versions), 5 files" in capsys.readouterr().out
    with open_archive(cwd / "archives" / "copy.sqlite") as archive:
        assert archive.get_site().origin == "capture"
        assert len(archive.pages_with_status("deleted")) == 1
        assert archive.run_info(archive.last_run("import"))["foreign"] is False


def test_sync_and_purge_refuse_an_imported_file(cwd, capsys):
    one_page(cwd / "t.warc.gz")
    assert main(["import", "t.warc.gz"]) == 0
    assert main(["sync", "t.warc.gz"]) == 2
    assert "sync needs a URL" in capsys.readouterr().out
    assert main(["purge", "t.warc.gz"]) == 2
    assert "imported from a file" in capsys.readouterr().out


def test_render_of_a_file_never_imported_says_so(cwd, capsys):
    one_page(cwd / "t.warc.gz")
    assert main(["render", "t.warc.gz"]) == 2
    assert "Nothing is archived" in capsys.readouterr().out
    assert not (cwd / "archives").exists()


def test_an_imported_file_can_be_exported_again(cwd):
    one_page(cwd / "t.warc.gz")
    assert main(["import", "t.warc.gz"]) == 0
    assert main(["export", "t.warc.gz", "--output", "again.wacz"]) == 0
    assert main(["import", "again.wacz"]) == 0
    with open_archive(cwd / "archives" / "again.sqlite") as archive:
        assert archive.get_site().origin == "import"
        assert [p.url for p in archive.pages_with_status("current")] == ["https://e.com/a"]


def test_a_wacz_with_an_empty_page_list_is_read_like_a_warc(cwd, capsys):
    from tests.warc_fixture import write_wacz_around
    one_page(cwd / "a.warc.gz")
    write_wacz_around(cwd / "empty.wacz", [cwd / "a.warc.gz"], pages=[])
    assert main(["import", "empty.wacz"]) == 0
    assert "Imported empty.wacz: 1 pages" in capsys.readouterr().out


def test_an_import_does_not_disturb_another_that_is_running(cwd, capsys):
    import os
    one_page(cwd / "t.warc.gz")
    (cwd / "archives").mkdir()
    building = cwd / "archives" / "t.sqlite.importing"
    building.write_bytes(b"another import's work")
    lock = cwd / "archives" / "t.sqlite.importing.lock"
    lock.write_text(str(os.getppid()))          # a live process that is not this one
    assert main(["import", "t.warc.gz"]) == 2
    assert "is being written by process" in capsys.readouterr().out
    assert building.read_bytes() == b"another import's work" and lock.exists()
    lock.write_text("999999999")                # a process that is gone: a leftover
    assert main(["import", "t.warc.gz"]) == 0
    assert [p.name for p in (cwd / "archives").iterdir()] == ["t.sqlite"]


# --- topic: a page list, an archive and a PDF from a wiki ZIM

def radio_zim(path, broken_images=False):
    from tests.zim_fixture import radio_entries, write_zim
    entries, redirects = radio_entries(broken_images)
    return write_zim(path, entries, redirects=redirects, main="Amateur_radio")


WIKI = "https://en.wikipedia.org/wiki/"


def test_topic_writes_a_list_imports_and_prints(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    assert main(["topic", "amateur radio", "--zim", "w.zim"]) == 0
    out = capsys.readouterr().out
    assert "Starting from: Amateur radio" in out
    assert "5 articles have two or more of these" in out
    assert "Imported w.zim: 5 pages (5 versions)" in out
    listed = (cwd / "lists" / "amateur-radio.txt").read_text(encoding="utf-8")
    assert WIKI + "Morse_code" in listed
    assert rendered == [1]
    with open_archive(cwd / "archives" / "amateur-radio.sqlite") as archive:
        info = archive.run_info(archive.last_run("import"))
        assert info["zim"] == {"name": "w.zim", "scraper": "mwoffliner 2.0.0",
                               "date": info["zim"]["date"]}
        assert info["zim"]["date"].startswith("2026-08-25")
        assert info["topic"] == "amateur radio" and info["max"] == 500
        assert info["start"] == WIKI + "Amateur_radio" and info["foreign"] is True
        assert archive.get_site().origin == "import"
        assert archive.get_site().start_url == WIKI + "Amateur_radio"


def test_topic_says_when_fewer_than_max_qualify(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim"])
    assert "fewer than --max 500" in capsys.readouterr().out


def test_topic_max_cuts_the_list(cwd, rendered, capsys):
    from sitepdf.urllist import read_url_list
    radio_zim(cwd / "w.zim")
    assert main(["topic", "amateur radio", "--zim", "w.zim", "--max", "2"]) == 0
    assert "keeping the first 2" in capsys.readouterr().out
    assert len(read_url_list(cwd / "lists" / "amateur-radio.txt")) == 2


def test_topic_list_only_stops_before_importing(cwd, rendered):
    radio_zim(cwd / "w.zim")
    assert main(["topic", "amateur radio", "--zim", "w.zim", "--list-only"]) == 0
    assert (cwd / "lists" / "amateur-radio.txt").exists()
    assert not (cwd / "archives").exists() and rendered == []


def test_topic_second_run_reuses_the_archive(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim"])
    capsys.readouterr()
    assert main(["topic", "amateur radio", "--zim", "w.zim"]) == 0
    assert "Imported" not in capsys.readouterr().out and rendered == [1, 1]


def test_topic_will_not_replace_an_edited_list(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim", "--list-only"])
    path = cwd / "lists" / "amateur-radio.txt"
    path.write_text(path.read_text(encoding="utf-8").replace(WIKI + "Antenna", "#"),
                    encoding="utf-8")
    edited = path.read_bytes()
    capsys.readouterr()
    assert main(["topic", "amateur radio", "--zim", "w.zim"]) == 2
    out = capsys.readouterr().out
    assert "--pages lists/amateur-radio.txt" in out and "--replace-list" in out
    assert path.read_bytes() == edited and rendered == []
    assert main(["topic", "amateur radio", "--zim", "w.zim", "--replace-list"]) == 0
    assert path.read_bytes() != edited


def test_topic_pages_prints_an_edited_list_and_rebuilds(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim"])
    path = cwd / "lists" / "amateur-radio.txt"
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if "Antenna" not in l]
    lines += [WIKI + "Ham_radio",       # a redirect title
              WIKI + "Not_in_the_file"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    capsys.readouterr()
    assert main(["topic", "--pages", "lists/amateur-radio.txt", "--zim", "w.zim"]) == 0
    out = capsys.readouterr().out
    assert "Imported w.zim: 4 pages" in out and "1 listed pages are not in the ZIM" in out
    assert rendered == [1, 1]
    with open_archive(cwd / "archives" / "amateur-radio.sqlite") as archive:
        assert archive.get_page(WIKI + "Antenna") is None
        assert archive.get_page(WIKI + "Morse_code") is not None
        assert archive.run_info(archive.last_run("import"))["topic"] is None


def test_topic_pages_with_nothing_in_the_zim_fails(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    (cwd / "l.txt").write_text(WIKI + "Nope\n", encoding="utf-8")
    assert main(["topic", "--pages", "l.txt", "--zim", "w.zim"]) == 2
    assert "None of the pages in l.txt are in w.zim" in capsys.readouterr().out
    assert not (cwd / "archives" / "l.sqlite").exists() and rendered == []


def test_topic_zim_comes_from_the_environment(cwd, rendered, monkeypatch):
    radio_zim(cwd / "w.zim")
    monkeypatch.setenv("SITEPDF_ZIM", str(cwd / "w.zim"))
    assert main(["topic", "amateur radio", "--list-only"]) == 0
    assert (cwd / "lists" / "amateur-radio.txt").exists()


@pytest.mark.parametrize("argv, text", [
    (["topic", "amateur radio"], "--zim"),
    (["topic", "amateur radio", "--zim", "gone.zim"], "does not exist"),
    (["topic", "--zim", "w.zim"], "phrase"),
    (["topic", "amateur radio", "--pages", "l.txt", "--zim", "w.zim"], "phrase"),
    (["topic", "amateur radio", "--zim", "w.zim", "--scope", "/wiki"], "--scope"),
    (["topic", "amateur radio", "--zim", "w.zim", "--include", "x"], "--include"),
    (["topic", "amateur radio", "--zim", "w.zim", "--exclude", "x"], "--exclude"),
    (["topic", "amateur radio", "--zim", "w.zim", "--profile", "mediawiki"], "--profile"),
    (["topic", "zzzz qqqq", "--zim", "w.zim"], "--start"),
    (["topic", "amateur radio", "--zim", "w.zim", "--max", "0"], "--max"),
])
def test_topic_refusals(cwd, rendered, capsys, monkeypatch, argv, text):
    monkeypatch.delenv("SITEPDF_ZIM", raising=False)
    radio_zim(cwd / "w.zim")
    try:
        code = main(argv)
    except SystemExit as exit_:      # argparse refuses a bad number itself
        code = exit_.code
    captured = capsys.readouterr()
    assert code == 2
    assert text in captured.out + captured.err and rendered == []
    assert not (cwd / "archives").exists()


def test_topic_refuses_a_file_that_is_not_a_zim(cwd, rendered, capsys):
    (cwd / "bad.zim").write_bytes(b"nope")
    assert main(["topic", "amateur radio", "--zim", "bad.zim"]) == 2
    assert "bad.zim" in capsys.readouterr().out


def test_topic_reports_missing_and_oversized_files(cwd, rendered, capsys):
    # Amateur_radio names an image that is absent and one of 300,000 bytes
    radio_zim(cwd / "w.zim", broken_images=True)
    assert main(["topic", "amateur radio", "--zim", "w.zim", "--max-asset-size", "0.1"]) == 0
    out = capsys.readouterr().out
    assert ("2 files the pages need were not stored: 1 not in the ZIM, "
            "1 larger than --max-asset-size") in out


def test_topic_start_names_the_article(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    assert main(["topic", "amateur radio", "--zim", "w.zim", "--start", "Morse code",
                 "--list-only"]) == 0
    assert "Starting from: Morse code" in capsys.readouterr().out


def test_a_topic_archive_cannot_be_purged_or_synced(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim"])
    capsys.readouterr()
    assert main(["purge", "lists/amateur-radio.txt"]) == 2


# --- topic: findings of the branch review

def test_topic_will_not_replace_an_archive_it_did_not_make(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    one_page(cwd / "talks.warc.gz")
    assert main(["import", "talks.warc.gz", "--archive", "archives/amateur-radio.sqlite"]) == 0
    before = (cwd / "archives" / "amateur-radio.sqlite").read_bytes()
    capsys.readouterr()
    assert main(["topic", "amateur radio", "--zim", "w.zim"]) == 2
    assert "was not made by topic" in capsys.readouterr().out
    assert (cwd / "archives" / "amateur-radio.sqlite").read_bytes() == before
    assert rendered == []


def test_a_failed_rebuild_keeps_the_old_archive(cwd, rendered, capsys, monkeypatch):
    import site_pdf
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim"])
    path = cwd / "lists" / "amateur-radio.txt"
    path.write_text(path.read_text(encoding="utf-8").replace(WIKI + "Antenna", "#"),
                    encoding="utf-8")
    monkeypatch.setattr(site_pdf, "build_archive", lambda *a, **k: (2, None, None))
    assert main(["topic", "--pages", "lists/amateur-radio.txt", "--zim", "w.zim"]) == 2
    with open_archive(cwd / "archives" / "amateur-radio.sqlite") as archive:
        assert archive.get_page(WIKI + "Antenna") is not None    # the old one, whole


def test_a_rebuild_replaces_the_archive_and_clears_printed_pages(cwd, rendered, capsys):
    from sitepdf.publish import CACHE_NAME
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim"])
    work = cwd / "work" / "amateur-radio"
    work.mkdir(parents=True, exist_ok=True)
    old = work / "1-0123456789.pdf"      # version 1, printed from the old archive
    assert CACHE_NAME.match(old.name)
    old.write_bytes(b"%PDF-1.7 old")
    (cwd / "archives" / "amateur-radio.sqlite-wal").write_bytes(b"stale")
    path = cwd / "lists" / "amateur-radio.txt"
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("http")]
    path.write_text("\n".join(reversed(lines)) + "\n", encoding="utf-8")
    assert main(["topic", "--pages", "lists/amateur-radio.txt", "--zim", "w.zim"]) == 0
    assert not old.exists()
    with open_archive(cwd / "archives" / "amateur-radio.sqlite") as archive:
        assert archive.get_site().start_url == WIKI + "Contesting"


def test_an_unchanged_list_keeps_the_printed_pages(cwd, rendered):
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim"])
    work = cwd / "work" / "amateur-radio"
    work.mkdir(parents=True, exist_ok=True)
    (work / "1-0123456789.pdf").write_bytes(b"%PDF-1.7 kept")
    assert main(["topic", "amateur radio", "--zim", "w.zim"]) == 0
    assert (work / "1-0123456789.pdf").exists()


def test_a_hand_written_address_in_another_encoding_is_still_the_page(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    (cwd / "mine.txt").write_text(
        f"{WIKI}Amateur_radio\n{WIKI}Radio_%28disambiguation%29\tThe other\n"
        f"{WIKI}Morse%5Fcode\n", encoding="utf-8")
    assert main(["topic", "--pages", "mine.txt", "--zim", "w.zim"]) == 0
    out = capsys.readouterr().out
    assert "Imported w.zim: 3 pages" in out and "not in the" not in out
    with open_archive(cwd / "archives" / "mine.sqlite") as archive:
        rows = archive.outline(archive.last_run("sync"))
        assert [r.title for r in rows] == ["Amateur radio", "The other", "Morse code"]


def test_topic_says_the_phrase_comes_first(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    assert main(["topic", "--zim", "w.zim", "amateur radio"]) == 2
    assert "comes first" in capsys.readouterr().out


def test_a_phrase_starting_with_a_dash_follows_two_dashes(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    assert main(["topic", "--", "-80 dBm", "--zim", "w.zim"]) == 2
    assert 'for "-80 dBm"' in capsys.readouterr().out


def test_topic_prints_where_its_addresses_point(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim", "--list-only"])
    out = capsys.readouterr().out
    assert "Addresses: https://en.wikipedia.org/wiki/" in out
    assert out.index("Starting from") < out.index("Links ")


# --- a ZIM file in place of a URL

def site_zim(path, extra_page=False):
    from tests.zim_fixture import crawl_zim, site_entries
    entries, redirects = site_entries(extra_page)
    return crawl_zim(path, entries, redirects=redirects, main="e.com/")


def test_a_zim_file_imports_and_prints(cwd, rendered, capsys):
    site_zim(cwd / "site.zim")
    assert main(["site.zim"]) == 0
    out = capsys.readouterr().out
    assert "Imported site.zim: 5 pages (5 versions)" in out and rendered == [1]
    with open_archive(cwd / "archives" / "site.sqlite") as archive:
        info = archive.run_info(archive.last_run("import"))
        assert info["zim"]["name"] == "site.zim" and "zimit" in info["zim"]["scraper"]
        assert info["file"] == "site.zim" and info["foreign"] is True
        assert archive.get_site().start_url.startswith("https://e.com")
        assert archive.get_site().origin == "import"
        assert archive.get_page("https://btn.e.org/w.html") is None
        titles = [r.title for r in archive.outline(archive.last_run("sync"))]
        assert titles[:3] == ["Home", "B", "A"]


def test_a_zim_second_run_reuses_and_a_changed_file_is_refused(cwd, rendered, capsys):
    site_zim(cwd / "site.zim")
    main(["site.zim"])
    capsys.readouterr()
    assert main(["site.zim"]) == 0 and "Imported" not in capsys.readouterr().out
    site_zim(cwd / "site.zim", extra_page=True)
    assert main(["site.zim"]) == 2
    assert "has changed since it was imported" in capsys.readouterr().out


def test_the_size_guard_stops_before_anything_is_made(cwd, rendered, capsys):
    site_zim(cwd / "site.zim")
    assert main(["site.zim", "--max-pages", "3"]) == 2
    out = capsys.readouterr().out
    assert "more than 3 pages" in out
    # a crawl: no topic route, and --pages is not offered as a way to make it smaller
    assert "--max-pages N" in out and "topic" not in out
    assert "--pages LIST.txt" in out and "every file in the ZIM is still copied" in out
    assert not (cwd / "archives").exists() and rendered == []


def test_pages_skips_the_guard_and_picks_the_pages(cwd, rendered, capsys):
    site_zim(cwd / "site.zim")
    (cwd / "two.txt").write_text("https://e.com/b\nhttps://e.com/a\n", encoding="utf-8")
    assert main(["site.zim", "--pages", "two.txt", "--max-pages", "1"]) == 0
    assert "Imported site.zim: 2 pages" in capsys.readouterr().out


def test_scope_and_exclude_apply_to_a_zim(cwd, rendered, capsys):
    site_zim(cwd / "site.zim")
    assert main(["site.zim", "--exclude", "/orphan$"]) == 0
    assert "Imported site.zim: 4 pages" in capsys.readouterr().out


def test_an_untested_scraper_is_imported_with_a_warning(cwd, rendered, capsys):
    from tests.zim_fixture import article, write_zim
    write_zim(cwd / "o.zim", [article("A", "A", "text")], main="A",
              metadata={"Scraper": "sotoki 3.0"})
    assert main(["o.zim"]) == 0
    out = capsys.readouterr().out
    assert "sotoki 3.0" in out and "Imported o.zim: 1 pages" in out


def test_an_old_zimit_file_is_refused_cleanly(cwd, rendered, capsys):
    from tests.zim_fixture import crawl_page, crawl_zim
    crawl_zim(cwd / "old.zim", [crawl_page("e.com/", "Home", "x")], main="e.com/",
              helpers=False, scraper="warc2zim 1.5.5,zimit 1.6.3")
    assert main(["old.zim"]) == 2
    assert "zimit 1.6.3" in capsys.readouterr().out and not (cwd / "archives").exists()


def test_a_zim_reports_what_was_too_large(cwd, rendered, capsys):
    from tests.zim_fixture import crawl_page, crawl_zim
    crawl_zim(cwd / "big.zim", [
        crawl_page("e.com/", "Home", '<img src="big.bin">'),
        ("e.com/big.bin", "", "application/octet-stream", b"\0" * 20_000)], main="e.com/")
    assert main(["big.zim", "--max-asset-size", "0.01", "--verbose"]) == 0   # about 10 KB
    out = capsys.readouterr().out
    assert "1 files the pages need were not stored: 0 not in the ZIM, 1 larger" in out
    assert "https://e.com/big.bin" in out


def test_export_imports_a_file_first(cwd, capsys):
    site_zim(cwd / "site.zim")
    assert main(["export", "site.zim"]) == 0
    out = capsys.readouterr().out
    assert "Imported site.zim" in out and "Wrote site.wacz" in out
    assert (cwd / "site.wacz").exists()


def test_export_imports_a_warc_first_too(cwd, capsys):
    one_page(cwd / "talks.warc.gz")
    assert main(["export", "talks.warc.gz"]) == 0
    assert (cwd / "talks.wacz").exists()


def test_export_refuses_a_file_that_changed_since_its_import(cwd, capsys):
    site_zim(cwd / "site.zim")
    assert main(["import", "site.zim"]) == 0
    site_zim(cwd / "site.zim", extra_page=True)
    capsys.readouterr()
    assert main(["export", "site.zim"]) == 2
    assert "has changed since it was imported" in capsys.readouterr().out


def test_sync_refuses_a_zim(cwd, capsys):
    site_zim(cwd / "site.zim")
    assert main(["sync", "site.zim"]) == 2


def test_pages_on_a_wiki_zim_takes_only_what_those_pages_need(cwd, rendered, capsys):
    from tests.zim_fixture import PNG, article, write_zim
    write_zim(cwd / "w.zim", [
        article("A", "Alpha", "one", images=["_assets_/x/a.png"]),
        article("B", "Beta", "two", images=["_assets_/x/b.png"]),
        ("_assets_/x/a.png", "", "image/png", PNG),
        ("_assets_/x/b.png", "", "image/png", PNG + b"b"),
        ("_mw_/site.css", "", "text/css", "a{}"),
    ], main="A")
    (cwd / "one.txt").write_text(WIKI + "A\n", encoding="utf-8")
    assert main(["w.zim", "--pages", "one.txt"]) == 0
    assert "Imported w.zim: 1 pages" in capsys.readouterr().out
    with open_archive(cwd / "archives" / "w.sqlite") as archive:
        stored = {row["url"] for row in archive.db.execute("SELECT url FROM asset")}
    assert WIKI + "_assets_/x/a.png" in stored
    assert WIKI + "_assets_/x/b.png" not in stored and WIKI + "B" not in stored


def test_a_wacz_made_from_a_zim_says_so(cwd, capsys):
    import json, zipfile
    site_zim(cwd / "site.zim")
    assert main(["export", "site.zim"]) == 0
    with zipfile.ZipFile(cwd / "site.wacz") as z:
        package = json.loads(z.read("datapackage.json"))
    assert package["source"].startswith("converted from ZIM site.zim (warc2zim 2.3.1")
    assert package["source"].endswith(", 2026-08-25)")
    assert package["mainPageUrl"].startswith("https://e.com")


def test_a_topic_archive_exports_by_its_list_with_the_note(cwd, rendered, capsys):
    import json, zipfile
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim"])
    assert main(["export", "lists/amateur-radio.txt"]) == 0
    with zipfile.ZipFile(cwd / "amateur-radio.wacz") as z:
        assert json.loads(z.read("datapackage.json"))["source"].startswith(
            "converted from ZIM w.zim (mwoffliner 2.0.0")


def test_an_ordinary_export_has_no_source_note(cwd, capsys):
    import json, zipfile
    one_page(cwd / "talks.warc.gz")
    main(["export", "talks.warc.gz"])
    with zipfile.ZipFile(cwd / "talks.wacz") as z:
        assert "source" not in json.loads(z.read("datapackage.json"))


def test_a_source_note_cannot_carry_line_breaks_or_run_on(cwd, capsys):
    import json, zipfile
    from warcio.archiveiterator import ArchiveIterator
    from tests.zim_fixture import crawl_page, crawl_zim
    crawl_zim(cwd / "x.zim", [crawl_page("e.com/", "Home", "x")], main="e.com/",
              scraper="zimit 3.1.3\r\nevil: yes\x00" + "z" * 5000)
    assert main(["export", "x.zim"]) == 0
    with zipfile.ZipFile(cwd / "x.wacz") as z:
        note = json.loads(z.read("datapackage.json"))["source"]
        name = next(n for n in z.namelist() if n.startswith("archive/"))
        with z.open(name) as f:
            info = next(iter(ArchiveIterator(f))).content_stream().read()
    assert not any(ord(c) < 32 or ord(c) == 127 for c in note) and len(note) <= 300
    assert b"\nevil:" not in info and info.count(b"source:") == 1


def test_a_different_pages_list_is_not_silently_ignored(cwd, rendered, capsys):
    site_zim(cwd / "site.zim")
    (cwd / "one.txt").write_text("https://e.com/a\n", encoding="utf-8")
    (cwd / "two.txt").write_text("https://e.com/a\nhttps://e.com/b\n", encoding="utf-8")
    assert main(["site.zim", "--pages", "one.txt"]) == 0
    assert main(["site.zim", "--pages", "one.txt"]) == 0          # the same list: reused
    capsys.readouterr()
    assert main(["site.zim", "--pages", "two.txt"]) == 2
    assert "one.txt" not in (out := capsys.readouterr().out) and "--pages" in out
    assert main(["site.zim"]) == 2
    assert "--pages" in capsys.readouterr().out
    with open_archive(cwd / "archives" / "site.sqlite") as archive:
        assert archive.get_page("https://e.com/b") is None        # untouched


def test_an_archive_imported_without_a_list_still_reuses(cwd, rendered, capsys):
    one_page(cwd / "talks.warc.gz")
    assert main(["talks.warc.gz"]) == 0
    capsys.readouterr()
    assert main(["talks.warc.gz"]) == 0 and "Imported" not in capsys.readouterr().out


def test_the_size_guard_on_a_wiki_names_three_ways_on(cwd, rendered, capsys):
    from tests.zim_fixture import article, write_zim
    write_zim(cwd / "w.zim", [article(n, n, "x") for n in "ABCDE"], main="A")
    assert main(["w.zim", "--max-pages", "3"]) == 2
    out = capsys.readouterr().out
    for way in ('topic "PHRASE"', "--pages LIST.txt", "--max-pages N"):
        assert way in out
    assert "still copied" not in out


def test_a_crawl_with_no_start_page_is_refused_before_anything_is_read(cwd, capsys,
                                                                       monkeypatch):
    from sitepdf import zimread
    from tests.zim_fixture import ZIMIT, crawl_page, write_zim
    write_zim(cwd / "n.zim", [crawl_page("e.com/", "Home", "x"),
                              ("_zim_static/wombatSetup.js", "", "text/javascript", "//")],
              metadata={"Scraper": ZIMIT, "Source": ""})
    monkeypatch.setattr(zimread, "whole_records",
                        lambda *a, **k: pytest.fail("entries were read"))
    assert main(["n.zim"]) == 2
    assert "has no start page" in capsys.readouterr().out
    assert not (cwd / "archives").exists()


def test_a_scraper_name_is_printed_without_control_characters(cwd, rendered, capsys):
    from tests.zim_fixture import article, write_zim
    write_zim(cwd / "o.zim", [article("A", "A", "text")], main="A",
              metadata={"Scraper": "sotoki\x1b[31m 3.0\r\nx"})
    assert main(["o.zim"]) == 0
    out = capsys.readouterr().out
    assert "sotoki [31m 3.0 x" in out and "\x1b" not in out and "\r" not in out


# --- topic: the smaller findings of its review

def odd_zim(path):
    from tests.zim_fixture import PNG, article, write_zim
    return write_zim(path, [
        ("Amateur_radio", "Amateur radio", "text/html",
         '<html><head><link rel="canonical" href="https://en.wikipedia.org/wiki/Amateur_radio">'
         '<link rel="stylesheet" href="./_mw_/site.css?v=1"></head><body><h1>Amateur radio</h1>'
         '<img src="./_assets_/gone.png?x=2"></body></html>'),
        article("Folder/", "Folder", "a title that ends in a slash"),
        article("Docs/index.html", "Docs index", "a title that ends in index.html"),
        article("Who?", "Who?", "a title with a question mark"),
        ("Report.pdf", "Report", "application/pdf", b"%PDF-1.4"),
        ("_mw_/site.css", "", "text/css", "a{}"),
    ], main="Amateur_radio")


def test_titles_normalising_would_lose_are_still_found(cwd, rendered, capsys):
    odd_zim(cwd / "w.zim")
    (cwd / "mine.txt").write_text(
        f"{WIKI}Amateur_radio\n{WIKI}Folder/\n{WIKI}Docs/index.html\n{WIKI}Who?\n",
        encoding="utf-8")
    assert main(["topic", "--pages", "mine.txt", "--zim", "w.zim"]) == 0
    out = capsys.readouterr().out
    assert "Imported w.zim: 4 pages" in out and "listed pages are not in the ZIM" not in out


def test_a_file_reference_with_a_query_is_found_or_counted(cwd, rendered, capsys):
    odd_zim(cwd / "w.zim")
    (cwd / "mine.txt").write_text(f"{WIKI}Amateur_radio\n", encoding="utf-8")
    assert main(["topic", "--pages", "mine.txt", "--zim", "w.zim", "--verbose"]) == 0
    out = capsys.readouterr().out
    assert "1 files the pages need were not stored: 1 not in the ZIM, 0 larger" in out
    assert "_assets_/gone.png" in out
    with open_archive(cwd / "archives" / "mine.sqlite") as archive:
        stored = {row["url"] for row in archive.db.execute("SELECT url FROM asset")}
        info = archive.run_info(archive.last_run("import"))
    assert WIKI + "_mw_/site.css" in stored
    assert info["max"] is None and info["missing"] == 1 and info["too_large"] == 0


def test_a_listed_entry_that_is_not_a_page_is_reported_and_skipped(cwd, rendered, capsys):
    odd_zim(cwd / "w.zim")
    (cwd / "mine.txt").write_text(f"{WIKI}Amateur_radio\n{WIKI}Report.pdf\n",
                                  encoding="utf-8")
    assert main(["topic", "--pages", "mine.txt", "--zim", "w.zim"]) == 0
    out = capsys.readouterr().out
    assert "Imported w.zim: 1 pages" in out and "1 listed entries are not pages" in out


def test_a_reused_topic_archive_still_says_what_was_left_out(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim", broken_images=True)
    main(["topic", "amateur radio", "--zim", "w.zim"])
    first = capsys.readouterr().out
    line = next(l for l in first.splitlines() if "were not stored" in l)
    assert main(["topic", "amateur radio", "--zim", "w.zim"]) == 0
    again = capsys.readouterr().out
    assert "Imported" not in again and line in again


def test_a_changed_size_limit_rebuilds_a_topic_archive(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim"])
    capsys.readouterr()
    assert main(["topic", "amateur radio", "--zim", "w.zim", "--max-asset-size", "7"]) == 0
    assert "Imported w.zim" in capsys.readouterr().out
    assert main(["topic", "amateur radio", "--zim", "w.zim", "--max-asset-size", "7"]) == 0
    assert "Imported" not in capsys.readouterr().out


def test_a_phrase_in_another_script_names_its_own_list(cwd, rendered, capsys):
    from tests.zim_fixture import article, write_zim
    write_zim(cwd / "j.zim", [article("日本語", "日本語", "日本語 の 記事")], main="日本語")
    assert main(["topic", "日本語", "--zim", "j.zim", "--list-only"]) == 0
    assert (cwd / "lists" / "日本語.txt").exists()


def test_a_cut_selection_says_about(cwd, rendered, capsys):
    radio_zim(cwd / "w.zim")
    main(["topic", "amateur radio", "--zim", "w.zim", "--list-only", "--max", "2"])
    assert "about 6 articles have two or more of these; keeping the first 2" in \
        capsys.readouterr().out


def test_a_zim_that_breaks_while_read_gives_a_message(cwd, rendered, capsys, monkeypatch):
    import libzim.reader
    radio_zim(cwd / "w.zim")
    real = libzim.reader.Archive

    class Breaking:
        def __init__(self, path):
            self._real = real(path)

        def __getattr__(self, name):
            if name == "get_entry_by_path":
                def broken(path):
                    raise RuntimeError("Cannot read cluster 7")
                return broken
            return getattr(self._real, name)

    monkeypatch.setattr("sitepdf.zimread._Archive", Breaking)
    assert main(["topic", "amateur radio", "--zim", "w.zim"]) == 2
    out = capsys.readouterr().out
    assert "w.zim could not be read" in out and "Cannot read cluster 7" in out


def test_importing_a_warc_does_not_load_the_zim_library(cwd):
    import subprocess, sys
    from pathlib import Path
    one_page(cwd / "talks.warc.gz")
    repo = Path(__file__).resolve().parent.parent
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from site_pdf import main; "
            "assert main(['import', 'talks.warc.gz']) == 0; "
            "assert 'libzim' not in sys.modules, 'libzim was loaded'")
    done = subprocess.run([sys.executable, "-c", code, str(repo)], cwd=cwd,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-400:]


# --- the version

def test_version_flag_prints_the_version(capsys):
    import sitepdf
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == f"sitepdf {sitepdf.__version__}"


def test_the_version_is_1_0_1_and_is_written_in_one_place():
    import tomllib
    from pathlib import Path
    import sitepdf
    assert sitepdf.__version__ == "1.0.1"
    project = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    assert "version" not in project["project"]
    assert project["project"]["dynamic"] == ["version"]
    assert project["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "sitepdf.__version__"}
