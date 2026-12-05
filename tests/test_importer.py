from pathlib import Path

import pytest

from sitepdf.archive import open_archive
from sitepdf.importer import NothingToImport, import_foreign
from sitepdf.modes import RenderMode, parse_when
from sitepdf.publish import select_pages
from sitepdf.sidebar import NavNode
from sitepdf.warcread import ListedPage
from tests.warc_fixture import write_warc

D1, D2 = "2026-11-01T10:00:00Z", "2026-11-08T10:00:00Z"


def HTML(title, extra=""):
    return (f"<html><head><title>{title}</title></head>"
            f"<body><h1>{title}</h1><p>{extra}</p></body></html>").encode()


@pytest.fixture
def run(tmp_path):
    opened = []

    def go(entries, **kwargs):
        write_warc(tmp_path / "in.warc.gz", entries)
        manager = open_archive(tmp_path / f"new{len(opened)}.sqlite")
        archive = manager.__enter__()
        opened.append(manager)
        stats = import_foreign(archive, tmp_path / "in.warc.gz",
                               listed=kwargs.pop("listed", None), max_size=10_000, **kwargs)
        return archive, stats

    yield go
    for manager in opened:
        manager.__exit__(None, None, None)


def as_of(day):
    return RenderMode(as_of=parse_when(day, end_of_day=True))


def test_html_responses_on_the_first_host_become_pages(run):
    archive, stats = run([
        dict(url="https://e.com/docs/", date=D1, body=HTML("Home")),
        dict(url="https://e.com/docs/s.css", date=D1, body=b"h1{}", headers=[("Content-Type", "text/css")]),
        dict(url="https://e.com/docs/a", date=D1, body=HTML("A")),
        dict(url="https://ads.example/frame.html", date=D1, body=HTML("Ad"))])
    pages = archive.pages_with_status("current")
    assert [p.url for p in pages] == ["https://e.com/docs", "https://e.com/docs/a"]
    assert (stats.pages, stats.versions, stats.files) == (2, 2, 2)   # css and the ad frame are files
    site = archive.get_site()
    assert (site.origin, site.host, site.scope_prefix, site.profile) == ("import", "e.com", "/", "generic")
    assert site.start_url == "https://e.com/docs"
    page = archive.get_page("https://e.com/docs/a")
    assert (page.first_seen, page.last_seen, page.fetch_url) == (
        "2026-11-01T10:00:00+00:00", "2026-11-01T10:00:00+00:00", "https://e.com/docs/a")
    version = archive.newest_version(page.id)
    assert (version.title, version.status_code, version.captured_at) == ("A", 200, "2026-11-01T10:00:00+00:00")
    assert version.record_id.startswith("urn:uuid:") and version.content_hash
    assert archive.newest_version(archive.get_page("https://e.com/docs").id).final_url == "https://e.com/docs/"
    assert archive.newest_asset_version("https://e.com/docs/a") is None    # promoted, not left as a file
    assert archive.db.execute("SELECT count(*) FROM asset").fetchone()[0] == 2
    outline = archive.outline(archive.last_run("sync"))
    assert [(r.level, r.title, r.url) for r in outline] == [
        (1, "Home", "https://e.com/docs"), (1, "A", "https://e.com/docs/a")]
    assert archive.run_info(archive.last_run("sync")) == {"import": True}


def test_two_captures_are_two_versions_and_as_of_picks_the_first(run):
    archive, stats = run([
        dict(url="https://e.com/a", date=D1, body=HTML("A", "one")),
        dict(url="https://e.com/a", date=D2, body=HTML("A", "two"))])
    page = archive.get_page("https://e.com/a")
    assert (stats.pages, stats.versions) == (1, 2)
    assert (page.first_seen[:10], page.last_seen[:10]) == ("2026-11-01", "2026-11-08")
    assert archive.newest_version(page.id).captured_at.startswith("2026-11-08")
    plan = select_pages(archive, as_of("2026-11-03"))
    assert plan is not None
    assert plan.versions["https://e.com/a"].captured_at.startswith("2026-11-01")
    assert select_pages(archive, as_of("2026-10-01")) is None


def test_listed_pages_set_the_pages_their_order_and_titles(run):
    entries = [dict(url=f"https://e.com/{n}", date=D1, body=HTML(n.upper())) for n in "abc"]
    entries.append(dict(url="https://e.com/s.css", date=D1, body=b"h1{}",
                        headers=[("Content-Type", "text/css")]))
    archive, stats = run(entries, listed=[
        ListedPage("https://e.com/c", "Third", D1), ListedPage("https://e.com/a#top", None, D1),
        ListedPage("https://e.com/zzz", None, D1), ListedPage("https://e.com/s.css", None, D1)])
    assert stats.listed_missing == ["https://e.com/zzz"] and stats.pages == 2
    assert stats.not_html == ["https://e.com/s.css"]
    outline = archive.outline(archive.last_run("sync"))
    assert [(r.title, r.url, r.in_sidebar) for r in outline] == [
        ("Third", "https://e.com/c", True), ("A", "https://e.com/a", False)]
    assert archive.newest_version(archive.get_page("https://e.com/c").id).title == "Third"
    assert archive.newest_asset_version("https://e.com/b") is not None    # not listed: stays a file


def test_a_listed_page_that_only_redirects_is_followed(run):
    archive, stats = run([
        dict(url="http://e.com/", date=D1, status=301, headers=[("Location", "https://www.e.com/")], body=b""),
        dict(url="https://www.e.com/", date=D1, body=HTML("Home"))],
        listed=[ListedPage("http://e.com/", "Start", D1)])
    assert stats.pages == 1 and stats.listed_missing == []
    assert archive.outline(archive.last_run("sync"))[0].title == "Start"
    (redirect,) = archive.redirects()
    assert (redirect.request_url, redirect.target, redirect.status_code, redirect.first_seen) == (
        "http://e.com/", "https://www.e.com/", 301, "2026-11-01T10:00:00+00:00")
    assert archive.aliases() == {"http://e.com": "https://www.e.com"}
    assert archive.newest_asset_version("http://e.com/") is None


def test_a_file_redirect_is_stored_under_the_first_url(run):
    archive, _ = run([
        dict(url="https://e.com/a", date=D1, body=HTML("A")),
        dict(url="https://e.com/logo", date=D1, status=302, headers=[("Location", "/img/logo.png")], body=b""),
        dict(url="https://e.com/img/logo.png", date=D1, body=b"PNG", headers=[("Content-Type", "image/png")]),
        dict(url="https://e.com/dead", date=D1, status=302, headers=[("Location", "/nowhere")], body=b""),
        dict(url="https://e.com/loop", date=D1, status=302, headers=[("Location", "/loop")], body=b"")])
    first = archive.newest_asset_version("https://e.com/logo")
    own = archive.newest_asset_version("https://e.com/img/logo.png")
    assert first.status_code == 200 and archive.get_blob(first.sha256) == b"PNG"
    assert first.content_type == "image/png"
    assert first.record_id != own.record_id
    assert archive.newest_asset_version("https://e.com/dead").sha256 is None
    assert archive.newest_asset_version("https://e.com/loop").sha256 is None
    assert archive.redirects() == []
    assert archive.db.execute(
        "SELECT count(*) FROM asset_version WHERE status_code BETWEEN 300 AND 399").fetchone()[0] == 0


def test_include_exclude_and_scope_filter_pages(run):
    entries = [dict(url=f"https://e.com{p}", date=D1, body=HTML(p))
               for p in ("/docs/a", "/docs/changelog", "/blog/x")]
    archive, stats = run(entries, scope="/docs/", excludes=["/changelog"])
    assert [p.url for p in archive.pages_with_status("current")] == ["https://e.com/docs/a"]
    site = archive.get_site()
    assert (site.excludes, site.scope_prefix) == (["/changelog"], "/docs/")
    archive2, _ = run(entries, includes=["/blog/"])
    assert [p.url for p in archive2.pages_with_status("current")] == ["https://e.com/blog/x"]


def test_the_sidebar_orders_the_outline_when_the_profile_finds_one(run):
    home = (Path(__file__).parent / "fixtures" / "mkdocs_sample.html").read_bytes()
    base = "https://docs.astral.sh/uv/"
    archive, _ = run([
        dict(url=base + "getting-started/installation/", date=D1, body=HTML("Installing")),
        dict(url=base + "getting-started/", date=D1, body=HTML("Start here")),
        dict(url=base + "zebra/", date=D1, body=HTML("Zebra")),
        dict(url=base, date=D1, body=home)], listed=[
        ListedPage(base, None, None), ListedPage(base + "zebra/", None, None),
        ListedPage(base + "getting-started/installation/", None, None),
        ListedPage(base + "getting-started/", None, None)])
    assert archive.get_site().profile == "mkdocs"
    outline = archive.outline(archive.last_run("sync"))
    root = "https://docs.astral.sh/uv"
    assert [(r.level, r.title, r.url) for r in outline][:3] == [
        (1, "Introduction", root), (1, "Getting started", root + "/getting-started"),
        (2, "Installation", root + "/getting-started/installation")]
    assert outline[-1].url == root + "/zebra" and not outline[-1].in_sidebar
    assert all(r.url is None or archive.get_page(r.url) for r in outline)


def test_an_outline_from_a_page_list_keeps_its_groups(run):
    entries = [dict(url=f"https://e.com/{n}", date=D1, body=HTML(n)) for n in "abc"]
    group = NavNode("Part one", None, [NavNode("", "https://e.com/c"), NavNode("First", "https://e.com/a"),
                                       NavNode("", "https://e.com/missing")])
    archive, _ = run(entries, outline=[group], listed=[
        ListedPage("https://e.com/c", None, None), ListedPage("https://e.com/a", "First", None),
        ListedPage("https://e.com/missing", None, None)])
    rows = archive.outline(archive.last_run("sync"))
    assert [(r.level, r.title, r.url) for r in rows] == [
        (1, "Part one", None), (2, "c", "https://e.com/c"), (2, "First", "https://e.com/a")]


def test_no_html_at_all_raises(run):
    with pytest.raises(NothingToImport):
        run([dict(url="https://e.com/s.css", date=D1, body=b"h1{}",
                  headers=[("Content-Type", "text/css")])])


def test_a_too_large_body_is_a_skipped_file(run):
    archive, stats = run([dict(url="https://e.com/a", date=D1, body=HTML("A")),
                          dict(url="https://e.com/big.bin", date=D1, body=b"x" * 20_000,
                               headers=[("Content-Type", "application/octet-stream")])])
    big = archive.newest_asset_version("https://e.com/big.bin")
    assert big.skipped and big.sha256 is None and stats.skipped_files == 1


def test_a_page_in_another_charset_gets_its_title_right(run):
    archive, _ = run([dict(url="https://e.com/a", date=D1, body="<h1>café</h1>".encode("latin-1"),
                           headers=[("Content-Type", "text/html; charset=iso-8859-1")])])
    version = archive.newest_version(archive.get_page("https://e.com/a").id)
    assert version.title == "café" and version.content_type == "text/html; charset=iso-8859-1"


def test_read_counts_are_passed_on(run):
    _, stats = run([dict(url="https://e.com/a", date=D1, body=HTML("A")),
                    dict(url="https://e.com/api", date=D1, method="POST", body=b"{}")])
    assert stats.read.non_get == 1 and stats.read.responses == 1


CSS_TYPE = [("Content-Type", "text/css")]


def test_a_not_modified_answer_never_stands_in_for_the_file(run):
    archive, stats = run([
        dict(url="https://e.com/a", date=D2, body=HTML("A")),
        dict(url="https://e.com/s.css", date=D1, body=b"h1{}", headers=CSS_TYPE),
        dict(url="https://e.com/s.css", date=D2, status=304, body=b"", headers=CSS_TYPE)])
    row = archive.asset_version_nearest("https://e.com/s.css", "2026-11-08T10:00:00+00:00")
    assert (row.status_code, archive.get_blob(row.sha256)) == (200, b"h1{}")
    assert stats.read.not_modified == 1 and stats.files == 1


def test_a_good_answer_is_preferred_to_a_nearer_error(run):
    archive, _ = run([
        dict(url="https://e.com/a", date=D2, body=HTML("A")),
        dict(url="https://e.com/s.css", date=D1, body=b"h1{}", headers=CSS_TYPE),
        dict(url="https://e.com/s.css", date=D2, status=404, body=b"gone", headers=CSS_TYPE),
        dict(url="https://e.com/only-error.css", date=D2, status=404, body=b"gone", headers=CSS_TYPE)])
    near = archive.asset_version_nearest
    assert near("https://e.com/s.css", "2026-11-08T10:00:00+00:00").status_code == 200
    assert near("https://e.com/only-error.css", "2026-11-08T10:00:00+00:00").status_code == 404


def test_records_from_a_zim_import_as_pages_files_and_aliases(tmp_path):
    from sitepdf.importer import import_records
    from sitepdf.zimread import ZimStats, open_zim, records
    from tests.zim_fixture import article, write_zim
    W = "https://en.wikipedia.org/wiki/"
    source = write_zim(tmp_path / "t.zim", [
        article("A", "Alpha", "one", links=["Bee"], images=["_assets_/x/a.webp"]),
        article("B", "Beta", "two"),
        ("_assets_/x/a.webp", "", "image/webp", b"RIFFxxxx"),
        ("_mw_/site.css", "", "text/css", "body{}"),
    ], redirects=[("Bee", "Bee", "B")])
    with open_zim(source) as zim, open_archive(tmp_path / "t.sqlite") as archive:
        where, zstats = zim.addresses("A"), ZimStats()
        stats = import_records(
            archive,
            lambda remember: records(zim, where, ["A", "B"], max_size=10**6,
                                     stats=zstats, remember=remember),
            name="t.zim",
            listed=[ListedPage(W + "A", "Alpha", None), ListedPage(W + "B", "Beta", None)],
            outline=[NavNode(title="Alpha", url=W + "A"), NavNode(title="Beta", url=W + "B")])
        assert (stats.pages, stats.versions) == (2, 2) and stats.files >= 2
        assert archive.get_site().origin == "import"
        assert [(row.level, row.title) for row in archive.outline(archive.last_run("sync"))] \
            == [(1, "Alpha"), (1, "Beta")]
        assert archive.get_page(W + "B") is not None
        assert archive.aliases() == {W + "Bee": W + "B"}   # the link to Bee leads to B


def test_nothing_to_import_names_what_was_read(tmp_path):
    from sitepdf.importer import import_records
    with open_archive(tmp_path / "e.sqlite") as archive:
        with pytest.raises(NothingToImport, match="empty.zim"):
            import_records(archive, lambda remember: [], name="empty.zim", listed=None)
