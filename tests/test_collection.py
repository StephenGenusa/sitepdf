import re
from pathlib import Path

import pymupdf
import pytest

from sitepdf.collection import Source, load_collection, merge_parts, source_argv

TOML = """
title = "Python Documentation"
output = "python.org-doc.pdf"

[[section]]
title = "Beginner"

  [[section.source]]
  title = "Beginner's Guide"
  url = "https://wiki.python.org/moin/BeginnersGuide"
  scope = "/moin/"
  include = ["/moin/BeginnersGuide"]
  hide_css = "#header { display: none }"

  [[section.source]]
  title = "Python FAQs"
  url = "https://docs.python.org/3/faq/"

[[section]]
title = "Advanced"

  [[section.source]]
  title = "Guido's Essays"
  url = "https://www.python.org/doc/essays/"
  exclude = ["/doc/essays/old/"]
"""


def write(tmp_path: Path, text: str = TOML) -> Path:
    path = tmp_path / "c.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_collection(tmp_path):
    c = load_collection(write(tmp_path))
    assert (c.title, c.output, c.name) == ("Python Documentation", "python.org-doc.pdf", "c")
    assert [s.title for s in c.sections] == ["Beginner", "Advanced"]
    guide = c.sections[0].sources[0]
    assert guide == Source("Beginner's Guide", "https://wiki.python.org/moin/BeginnersGuide",
                           scope="/moin/", excludes=[],
                           hide_css="#header { display: none }",
                           includes=["/moin/BeginnersGuide"])
    assert c.sections[1].sources[0].excludes == ["/doc/essays/old/"]


@pytest.mark.parametrize("text, message", [
    ("title = 'x'", "no [[section]]"),
    ("[[section]]\ntitle = 'A'", "section 'A' has no [[section.source]]"),
    ("[[section]]\ntitle = 'A'\n[[section.source]]\ntitle = 'S'", "needs a url"),
    ("not toml = = =", "is not valid TOML"),
])
def test_bad_collections_are_explained(tmp_path, text, message):
    with pytest.raises(ValueError, match=re.escape(message)):
        load_collection(write(tmp_path, text))


def test_source_argv_passes_its_settings_and_the_common_options(tmp_path):
    c = load_collection(write(tmp_path))
    guide = c.sections[0].sources[0]
    argv = source_argv("sync", guide, "c", Path("work/c/parts/1-1.pdf"), ["--delay", "4"])
    assert argv == ["sync", "https://wiki.python.org/moin/BeginnersGuide",
                    "--scope", "/moin/", "--include", "/moin/BeginnersGuide",
                    "--hide-css", "#header { display: none }",
                    "--archive", str(Path("archives/c/beginner-s-guide.sqlite")),
                    "--work-dir", str(Path("work/c/beginner-s-guide")),
                    "--output", str(Path("work/c/parts/1-1.pdf")), "--delay", "4"]
    essays = c.sections[1].sources[0]
    argv = source_argv("render", essays, "c", Path("p.pdf"), [])
    assert argv == ["render", "https://www.python.org/doc/essays/",
                    "--exclude", "/doc/essays/old/",
                    "--archive", str(Path("archives/c/guido-s-essays.sqlite")),
                    "--work-dir", str(Path("work/c/guido-s-essays")), "--output", "p.pdf"]


def make_part(path: Path, pages: int, toc: list) -> None:
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_text((72, 72), f"{path.stem} page {i + 1}")
    doc.set_toc(toc)
    doc.save(str(path))
    doc.close()


def test_merge_parts_nests_each_source_under_its_section(tmp_path):
    a, b, c = tmp_path / "a.pdf", tmp_path / "b.pdf", tmp_path / "c.pdf"
    make_part(a, 2, [[1, "Guide home", 1], [2, "Non-programmers", 2]])
    make_part(b, 1, [[1, "FAQ", 1]])
    make_part(c, 3, [[1, "Essays", 1]])
    out = tmp_path / "all.pdf"
    pages = merge_parts([("Beginner", "Beginner's Guide", a), ("Beginner", "Python FAQs", b),
                         ("Advanced", "Guido's Essays", c)], out)
    assert pages == 6
    with pymupdf.open(str(out)) as doc:
        assert doc.get_toc() == [
            # each part's lone top entry repeats its source title, so it is dropped
            [1, "Beginner", 1], [2, "Beginner's Guide", 1], [3, "Non-programmers", 2],
            [2, "Python FAQs", 3], [1, "Advanced", 4], [2, "Guido's Essays", 4]]


def test_collect_syncs_and_prints_each_source_then_merges(tmp_path, monkeypatch):
    from site_pdf import do_collect
    monkeypatch.chdir(tmp_path)
    path = write(tmp_path)
    calls = []

    def fake_run(argv):
        calls.append(argv[:2])
        if argv[0] == "sync" and "faq" in argv[1]:
            return 2  # this source could not be reached
        if argv[0] == "render":
            out = Path(argv[argv.index("--output") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            make_part(out, 1, [[1, argv[1], 1]])
        return 0

    code = do_collect([str(path), "--delay", "4"], run=fake_run)
    assert code == 1  # one source failed, the rest were merged
    assert calls == [
        ["sync", "https://wiki.python.org/moin/BeginnersGuide"],
        ["render", "https://wiki.python.org/moin/BeginnersGuide"],
        ["sync", "https://docs.python.org/3/faq/"],
        ["sync", "https://www.python.org/doc/essays/"],
        ["render", "https://www.python.org/doc/essays/"]]
    with pymupdf.open(str(tmp_path / "python.org-doc.pdf")) as doc:
        assert [t[1] for t in doc.get_toc()] == [
            "Beginner", "Beginner's Guide", "Advanced", "Guido's Essays"]


def test_collect_continues_after_a_source_raises(tmp_path, monkeypatch, capsys):
    from site_pdf import do_collect
    monkeypatch.chdir(tmp_path)

    def fake_run(argv):
        if "wiki.python.org" in argv[1]:
            raise RuntimeError("disk full")
        if argv[0] == "render":
            out = Path(argv[argv.index("--output") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            make_part(out, 1, [[1, argv[1], 1]])
        return 0

    assert do_collect([str(write(tmp_path))], run=fake_run) == 1
    assert "disk full" in capsys.readouterr().out
    with pymupdf.open(str(tmp_path / "python.org-doc.pdf")) as doc:
        assert [t[1] for t in doc.get_toc()][:2] == ["Beginner", "Python FAQs"]


def test_collect_render_only_skips_syncs(tmp_path, monkeypatch):
    from site_pdf import do_collect
    monkeypatch.chdir(tmp_path)
    calls = []
    do_collect([str(write(tmp_path)), "--render-only"],
               run=lambda argv: calls.append(argv[0]) or 0)
    assert calls == ["render", "render", "render"]


def test_collect_reports_a_bad_file(tmp_path, capsys):
    from site_pdf import do_collect
    assert do_collect([str(write(tmp_path, "title = 'x'"))], run=lambda argv: 0) == 2
    assert "no [[section]]" in capsys.readouterr().out


VERSIONS_PAGE = """<html><body><ul>
<li><a href="https://docs.python.org/release/3.10.0/">3.10.0</a></li>
<li><a href="https://docs.python.org/release/3.10.2/">3.10.2</a></li>
<li><a href="https://docs.python.org/release/3.9.18/">3.9.18</a></li>
<li><a href="https://docs.python.org/release/3.0/">3.0</a></li>
<li><a href="https://docs.python.org/release/3.0.1/">3.0.1</a></li>
<li><a href="https://docs.python.org/release/2.7.18/">2.7.18</a></li>
<li><a href="/doc/">Docs</a></li>
</ul></body></html>"""

WHATS_NEW = """
title = "What's New in Python"
output = "whatsnew.pdf"

[[section]]
title = "What's New"
  [section.sources_from]
  page = "https://www.python.org/doc/versions/"
  link = '^https://docs\\.python\\.org/release/(?P<minor>3\\.\\d+)(\\.\\d+)?/$'
  url = "{link}whatsnew/{minor}.html"
  title = "What's New in Python {minor}"
  one_per = "minor"
"""


def fake_get(pages):
    from sitepdf.discover import Fetched

    def get(url):
        if url in pages:
            return Fetched(url, 200, "text/html", pages[url])
        return Fetched(url, 404, "text/html", "")
    return get


def test_sources_from_a_page_of_links_newest_release_first(tmp_path):
    from sitepdf.collection import expand_sources
    c = load_collection(write(tmp_path, WHATS_NEW))
    spec = c.sections[0].sources_from
    sources = expand_sources(spec, get=fake_get({spec.page: VERSIONS_PAGE}))
    assert [(s.title, s.url, s.scope) for s in sources] == [
        ("What's New in Python 3.10",
         "https://docs.python.org/release/3.10.2/whatsnew/3.10.html",
         "/release/3.10.2/whatsnew/3.10.html"),
        ("What's New in Python 3.9",
         "https://docs.python.org/release/3.9.18/whatsnew/3.9.html",
         "/release/3.9.18/whatsnew/3.9.html"),
        ("What's New in Python 3.0",
         "https://docs.python.org/release/3.0.1/whatsnew/3.0.html",
         "/release/3.0.1/whatsnew/3.0.html")]


def test_sources_from_oldest_first_and_errors(tmp_path):
    from sitepdf.collection import expand_sources
    c = load_collection(write(tmp_path, WHATS_NEW.replace(
        'one_per = "minor"', 'one_per = "minor"\n  order = "oldest"')))
    spec = c.sections[0].sources_from
    sources = expand_sources(spec, get=fake_get({spec.page: VERSIONS_PAGE}))
    assert [s.title for s in sources][0] == "What's New in Python 3.0"
    with pytest.raises(ValueError, match="could not read"):
        expand_sources(spec, get=fake_get({}))


def test_a_section_needs_sources_or_a_source_list(tmp_path):
    c = load_collection(write(tmp_path, WHATS_NEW))
    assert c.sections[0].sources == [] and c.sections[0].sources_from is not None


def test_collect_expands_sources_from_before_running(tmp_path, monkeypatch):
    from site_pdf import do_collect
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sitepdf.discover.http_get",
                        fake_get({"https://www.python.org/doc/versions/": VERSIONS_PAGE}))
    calls = []
    do_collect([str(write(tmp_path, WHATS_NEW)), "--render-only"],
               run=lambda argv: calls.append(argv[1]) or 0)
    assert calls == ["https://docs.python.org/release/3.10.2/whatsnew/3.10.html",
                     "https://docs.python.org/release/3.9.18/whatsnew/3.9.html",
                     "https://docs.python.org/release/3.0.1/whatsnew/3.0.html"]


def test_collect_puts_listed_sources_before_the_ones_found_on_the_page(tmp_path, monkeypatch):
    """The versions page is a fake_get substitute for python.org; run is a recorder."""
    from site_pdf import do_collect
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sitepdf.discover.http_get",
                        fake_get({"https://www.python.org/doc/versions/": VERSIONS_PAGE}))
    listed = """
  [[section.source]]
  title = "What's New in Python 3.16 (in development)"
  url = "https://docs.python.org/3.16/whatsnew/3.16.html"
  scope = "/3.16/whatsnew/3.16.html"
"""
    calls = []
    do_collect([str(write(tmp_path, WHATS_NEW + listed)), "--render-only"],
               run=lambda argv: calls.append(argv[1]) or 0)
    assert calls == ["https://docs.python.org/3.16/whatsnew/3.16.html",
                     "https://docs.python.org/release/3.10.2/whatsnew/3.10.html",
                     "https://docs.python.org/release/3.9.18/whatsnew/3.9.html",
                     "https://docs.python.org/release/3.0.1/whatsnew/3.0.html"]


def test_merge_parts_drops_a_single_top_bookmark_that_repeats_the_source(tmp_path):
    a = tmp_path / "a.pdf"
    make_part(a, 2, [[1, "What's new in Python 3.15", 1], [2, "Summary", 2]])
    out = tmp_path / "all.pdf"
    merge_parts([("What's New", "What's New in Python 3.15", a)], out)
    with pymupdf.open(str(out)) as doc:
        assert doc.get_toc() == [[1, "What's New", 1], [2, "What's New in Python 3.15", 1],
                                 [3, "Summary", 2]]


def test_merge_parts_skips_missing_parts(tmp_path):
    a = tmp_path / "a.pdf"
    make_part(a, 1, [[1, "Only", 1]])
    out = tmp_path / "all.pdf"
    assert merge_parts([("S", "Missing", tmp_path / "nope.pdf"), ("S", "Here", a)], out) == 1
    with pymupdf.open(str(out)) as doc:
        assert doc.get_toc() == [[1, "S", 1], [2, "Here", 1]]


def test_merge_parts_saves_through_the_safe_save(tmp_path, monkeypatch):
    import pymupdf
    import sitepdf.collection as collection
    part = tmp_path / "a.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(str(part))
    calls = []
    monkeypatch.setattr(collection, "save_atomically",
                        lambda d, out: calls.append(out) or d.save(str(out)))
    assert collection.merge_parts([("S", "A", part)], tmp_path / "out.pdf") == 1
    assert calls == [tmp_path / "out.pdf"]
