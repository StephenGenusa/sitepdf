from pathlib import Path

import pymupdf
import pytest

from sitepdf.assemble import merge_pdfs, build_toc, rewrite_links, assemble
from sitepdf.manifest import PageEntry


def make_pdf(path: Path, texts: list[str], link_uri: str | None = None,
             meta_title: str | None = None) -> None:
    doc = pymupdf.open()
    for text in texts:
        page = doc.new_page()
        page.insert_text((72, 72), text)
        if link_uri:
            page.insert_link({"kind": pymupdf.LINK_URI,
                              "from": pymupdf.Rect(72, 60, 200, 80),
                              "uri": link_uri})
    if meta_title is not None:
        doc.set_metadata({"title": meta_title})
    doc.save(str(path))
    doc.close()


def setup_parts(work_dir: Path) -> list[PageEntry]:
    entries = [
        PageEntry(0, "A", 1, "https://quarto.example/notes/a.html",
                  status="rendered", pdf_name="0000.pdf"),
        PageEntry(1, "Section", 1, None),
        PageEntry(2, "B", 2, "https://quarto.example/notes/b.html",
                  status="rendered", pdf_name="0002.pdf"),
        PageEntry(3, "C", 2, "https://quarto.example/notes/c.html",
                  status="failed", pdf_name=None),
    ]
    make_pdf(work_dir / "0000.pdf", ["Page A"],
             link_uri="https://quarto.example/notes/b.html#setup-steps")
    make_pdf(work_dir / "0002.pdf", ["B intro", "setup steps here"])
    return entries


def test_merge_builds_page_map(tmp_path: Path):
    entries = setup_parts(tmp_path)
    doc, page_map, _ = merge_pdfs(entries, tmp_path)
    assert doc.page_count == 3
    assert page_map["https://quarto.example/notes/a.html"] == (0, 1)
    assert page_map["https://quarto.example/notes/b.html"] == (1, 2)
    doc.close()


FIXTURES = Path(__file__).parent / "fixtures"


def test_same_page_anchor_links_survive_the_merge(tmp_path: Path):
    # Chromium saves a link to #target as a named link; merging used to drop it
    import shutil
    make_pdf(tmp_path / "0000.pdf", ["first page"])
    shutil.copy(FIXTURES / "named_link.pdf", tmp_path / "0001.pdf")
    entries = [PageEntry(0, "A", 1, "https://e.com/a", status="rendered", pdf_name="0000.pdf"),
               PageEntry(1, "B", 1, "https://e.com/b", status="rendered", pdf_name="0001.pdf")]
    doc, page_map, _ = merge_pdfs(entries, tmp_path)
    assert page_map["https://e.com/b"] == (1, 2)
    links = doc[1].get_links()
    jumps = [l for l in links if l["kind"] == pymupdf.LINK_GOTO]
    assert [l["page"] for l in jumps] == [2]  # the fixture's page 2, after page A
    assert any(l.get("uri") == "https://example.com/" for l in links)  # web links stay
    doc.close()


def test_links_to_another_pages_anchor_use_its_recorded_position(tmp_path: Path):
    # the fixture's first page says "the target section", so a text search for
    # "target" lands on page 1; its recorded anchor is on page 2
    import shutil
    make_pdf(tmp_path / "0000.pdf", ["Page A"], link_uri="https://e.com/b#target")
    shutil.copy(FIXTURES / "named_link.pdf", tmp_path / "0001.pdf")
    entries = [PageEntry(0, "A", 1, "https://e.com/a", status="rendered", pdf_name="0000.pdf"),
               PageEntry(1, "B", 1, "https://e.com/b", status="rendered", pdf_name="0001.pdf")]
    doc, page_map, anchors = merge_pdfs(entries, tmp_path)
    assert anchors["https://e.com/b"]["target"][0] == 2
    assert rewrite_links(doc, entries, page_map, anchors=anchors) == 1
    jump = [l for l in doc[0].get_links() if l["kind"] == pymupdf.LINK_GOTO][0]
    assert jump["page"] == 2
    doc.close()


def test_saving_skips_the_duplicate_object_search():
    # garbage levels 3 and 4 search for duplicate objects; on a merged
    # 7,000-page manual that took hours and made the file no smaller
    from sitepdf.assemble import SAVE_OPTIONS
    assert SAVE_OPTIONS["garbage"] <= 1 and SAVE_OPTIONS["deflate"] is True


def test_build_toc_headers_point_to_first_descendant(tmp_path: Path):
    entries = setup_parts(tmp_path)
    doc, page_map, _ = merge_pdfs(entries, tmp_path)
    toc = build_toc(entries, page_map)
    assert toc == [
        [1, "A", 1],
        [1, "Section", 2],
        [2, "B", 2],
    ]  # failed entry C dropped, header points at B's start
    doc.close()


def test_rewrite_links_converts_internal_uri_to_goto(tmp_path: Path):
    entries = setup_parts(tmp_path)
    doc, page_map, _ = merge_pdfs(entries, tmp_path)
    n = rewrite_links(doc, entries, page_map)
    assert n == 1
    links = doc[0].get_links()
    assert len(links) == 1
    assert links[0]["kind"] == pymupdf.LINK_GOTO
    # fragment "setup-steps" matches text on B's second page (index 2)
    assert links[0]["page"] == 2
    doc.close()


def test_external_links_untouched(tmp_path: Path):
    entries = [PageEntry(0, "A", 1, "https://quarto.example/notes/a.html",
                         status="rendered", pdf_name="0000.pdf")]
    make_pdf(tmp_path / "0000.pdf", ["Page A"],
             link_uri="https://github.com/someone")
    doc, page_map, _ = merge_pdfs(entries, tmp_path)
    assert rewrite_links(doc, entries, page_map) == 0
    assert doc[0].get_links()[0]["kind"] == pymupdf.LINK_URI
    doc.close()


def test_build_toc_uses_page_title_outside_sidebar(tmp_path: Path):
    entries = [
        PageEntry(0, "Nav Text", 1, "https://e.com/docs/a", status="rendered",
                  pdf_name="0000.pdf", in_sidebar=True, page_title="A H1"),
        PageEntry(1, "Other pages", 1, None),
        PageEntry(2, "Slug", 2, "https://e.com/docs/b", status="rendered",
                  pdf_name="0002.pdf", page_title="B H1"),
    ]
    make_pdf(tmp_path / "0000.pdf", ["A"])
    make_pdf(tmp_path / "0002.pdf", ["B"])
    doc, page_map, _ = merge_pdfs(entries, tmp_path)
    assert build_toc(entries, page_map) == [
        [1, "Nav Text", 1],
        [1, "Other pages", 2],
        [2, "B H1", 2],
    ]
    doc.close()


def test_assemble_end_to_end(tmp_path: Path):
    entries = setup_parts(tmp_path)
    output = tmp_path / "final.pdf"
    result = assemble(entries, tmp_path, output)
    assert (result["pages"], result["links_rewritten"]) == (3, 1)
    with pymupdf.open(str(output)) as doc:
        assert doc.page_count == 3
        assert len(doc.get_toc()) == 3


def test_rewrite_links_follows_aliases(tmp_path: Path):
    entries = [
        PageEntry(0, "A", 1, "https://quarto.example/notes/a.html", status="rendered",
                  pdf_name="0000.pdf"),
        PageEntry(1, "B", 1, "https://quarto.example/notes/b.html", status="rendered",
                  pdf_name="0001.pdf"),
    ]
    make_pdf(tmp_path / "0000.pdf", ["Page A"],
             link_uri="https://quarto.example/notes/old-b.html")
    make_pdf(tmp_path / "0001.pdf", ["Page B"])
    doc, page_map, _ = merge_pdfs(entries, tmp_path)
    aliases = {"https://quarto.example/notes/old-b.html": "https://quarto.example/notes/b.html"}
    assert rewrite_links(doc, entries, page_map, aliases) == 1
    assert doc[0].get_links()[0]["page"] == 1
    doc.close()


def test_rewrite_links_matches_index_html_to_the_folder_page(tmp_path: Path):
    entries = [
        PageEntry(0, "A", 1, "https://quarto.example/notes/a", status="rendered",
                  pdf_name="0000.pdf"),
        PageEntry(1, "X", 1, "https://quarto.example/notes/x", status="rendered",
                  pdf_name="0001.pdf"),
    ]
    make_pdf(tmp_path / "0000.pdf", ["Page A"],
             link_uri="https://quarto.example/notes/x/index.html")
    make_pdf(tmp_path / "0001.pdf", ["Page X"])
    doc, page_map, _ = merge_pdfs(entries, tmp_path)
    assert rewrite_links(doc, entries, page_map) == 1
    assert doc[0].get_links()[0]["page"] == 1
    doc.close()


def test_rewrite_links_skips_malformed_uri(tmp_path: Path):
    entries = [PageEntry(0, "A", 1, "https://quarto.example/notes/a.html",
                         status="rendered", pdf_name="0000.pdf")]
    make_pdf(tmp_path / "0000.pdf", ["Page A"], link_uri="http://[bad/x")
    doc, page_map, _ = merge_pdfs(entries, tmp_path)
    assert rewrite_links(doc, entries, page_map) == 0
    doc.close()


def test_assemble_with_progress_reports_its_steps(tmp_path: Path, capsys):
    entries = setup_parts(tmp_path)
    output = tmp_path / "final.pdf"
    result = assemble(entries, tmp_path, output, progress=True)
    assert (result["pages"], result["links_rewritten"]) == (3, 1)
    out = capsys.readouterr().out
    assert "Merging: 0 of 2 (0%)" in out
    assert "Fixing links..." in out
    assert "Saving PDF (3 pages)..." in out


def test_save_replaces_the_old_pdf_only_when_the_new_one_is_complete(tmp_path: Path):
    from sitepdf.assemble import save_atomically
    output = tmp_path / "out.pdf"
    output.write_bytes(b"old good pdf")

    class Broken:
        def save(self, path, **options):
            Path(path).write_bytes(b"half")
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        save_atomically(Broken(), output)
    assert output.read_bytes() == b"old good pdf"
    assert [p.name for p in tmp_path.iterdir()] == ["out.pdf"]

    doc = pymupdf.open()
    doc.new_page()
    save_atomically(doc, output)
    assert pymupdf.open(str(output)).page_count == 1
    assert [p.name for p in tmp_path.iterdir()] == ["out.pdf"]


def test_links_to_wanted_pages_missing_from_the_pdf_are_reported(tmp_path: Path):
    entries = setup_parts(tmp_path)
    make_pdf(tmp_path / "0000.pdf", ["Page A"], link_uri="https://quarto.example/notes/c.html")
    make_pdf(tmp_path / "0002.pdf", ["B"], link_uri="https://github.com/x")
    result = assemble(entries, tmp_path, tmp_path / "out.pdf",
                      wanted=lambda url: url.startswith("https://quarto.example/notes/"))
    # C failed to print, so its link stays a web link; GitHub is not wanted
    assert result["missing_links"] == ["https://quarto.example/notes/c.html"]


def test_without_a_wanted_rule_nothing_is_reported(tmp_path: Path):
    entries = setup_parts(tmp_path)
    make_pdf(tmp_path / "0000.pdf", ["Page A"], link_uri="https://quarto.example/notes/c.html")
    result = assemble(entries, tmp_path, tmp_path / "out.pdf")
    assert result["missing_links"] == []


def test_pymupdf_link_warnings_are_dropped_and_other_messages_kept(capsys):
    import pymupdf
    import sitepdf.assemble  # noqa: F401  installs the filter
    pymupdf.message("skipping bad link / annot item 20.")
    pymupdf.message("skipping bad link / annot item 21.\n")
    pymupdf.message("something else")
    assert capsys.readouterr().out == "something else\n"
