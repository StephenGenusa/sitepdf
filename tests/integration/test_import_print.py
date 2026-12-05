"""Print WACZ and WARC files: this tool's own export, and files other tools write."""
import shutil
from pathlib import Path

import pymupdf
import pytest

from site_pdf import main
from tests.integration.test_archive_end_to_end import FIXTURE, QUIET, Server
from tests.warc_fixture import write_warc

pytestmark = pytest.mark.integration

D1, D2 = "2026-11-01T10:00:00Z", "2026-11-08T10:00:00Z"
RED, BLUE = 0xFF0000, 0x0000FF


def summary(pdf: Path):
    """(pages, the bookmarks, the links that jump inside the PDF)."""
    with pymupdf.open(str(pdf)) as doc:
        links = sorted((page.number, link["page"]) for page in doc
                       for link in page.get_links() if link["kind"] == pymupdf.LINK_GOTO)
        return doc.page_count, [tuple(entry[:3]) for entry in doc.get_toc()], links


def text_of(pdf: Path) -> str:
    with pymupdf.open(str(pdf)) as doc:
        return "\n".join(page.get_text() for page in doc)


def colour_of(pdf: Path, words: str) -> int:
    """The colour the text is drawn in."""
    with pymupdf.open(str(pdf)) as doc:
        for page in doc:
            for block in page.get_text("dict")["blocks"]:
                for line in block.get("lines", []):
                    for span in line["spans"]:
                        if words in span["text"]:
                            return span["color"]
    raise AssertionError(f"{words!r} is not in {pdf}")


def page(title, heading, extra=""):
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>'
            f'<link rel="stylesheet" href="/s.css"></head><body><h1>{heading}</h1>'
            f"{extra}</body></html>").encode()


def css(colour):
    return f"h1 {{ color: {colour} }}".encode()


CSS = [("Content-Type", "text/css")]


def two_captures(path: Path) -> None:
    link = '<p><a href="/a">Go to A</a></p>'
    write_warc(path, [
        dict(url="https://e.test/", date=D1, body=page("Home", "Home first", link)),
        dict(url="https://e.test/a", date=D1, body=page("A", "Alpha first")),
        dict(url="https://e.test/s.css", date="2026-11-01T10:00:05Z", headers=CSS,
             body=css("rgb(255, 0, 0)")),
        dict(url="https://e.test/", date=D2, body=page("Home", "Home second", link)),
        dict(url="https://e.test/a", date=D2, body=page("A", "Alpha second")),
        dict(url="https://e.test/s.css", date="2026-11-08T10:00:05Z", headers=CSS,
             body=css("rgb(0, 0, 255)")),
        dict(url="https://e.test/api", date=D2, method="POST", body=b"{}",
             headers=[("Content-Type", "application/json")])])


def test_export_import_print_matches_the_native_print(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "site"
    shutil.copytree(FIXTURE, root)
    server = Server(root)
    url = server.base + "/index.html"
    try:
        assert main([url, "--archive", "native.sqlite", "--output", "native.pdf", *QUIET]) == 0
    finally:
        server.stop()
    assert main(["export", url, "--archive", "native.sqlite", "--output", "site.wacz"]) == 0
    assert main(["site.wacz", "--output", "back.pdf"]) == 0
    assert (tmp_path / "archives" / "site.sqlite").exists()
    assert summary(tmp_path / "back.pdf") == summary(tmp_path / "native.pdf")
    assert text_of(tmp_path / "back.pdf") == text_of(tmp_path / "native.pdf")


def test_a_foreign_warc_prints_with_its_styles_and_the_right_capture(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    two_captures(tmp_path / "two.warc.gz")
    assert main(["two.warc.gz"]) == 0
    out = capsys.readouterr().out
    assert "Imported two.warc.gz: 2 pages (4 versions), 2 files" in out
    assert "1 responses were skipped (1 not GET" in out
    pages, bookmarks, links = summary(tmp_path / "two.pdf")
    assert pages == 2
    assert [(level, title) for level, title, _ in bookmarks] == [(1, "Home second"), (1, "Alpha second")]
    assert links == [(0, 1)]                    # the link from / to /a jumps inside the PDF
    assert colour_of(tmp_path / "two.pdf", "Alpha second") == BLUE
    assert "first" not in text_of(tmp_path / "two.pdf")

    assert main(["render", "two.warc.gz", "--as-of", "2026-11-03"]) == 0
    old = tmp_path / "two-asof-2026-11-03.pdf"
    assert colour_of(old, "Alpha first") == RED
    assert "second" not in text_of(old)


def test_a_latin1_page_prints_its_accents(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write_warc(tmp_path / "l1.warc.gz", [dict(
        url="https://e.test/", date=D1, body="<html><body><h1>caf\xe9 cr\xe8me</h1></body></html>".encode("latin-1"),
        headers=[("Content-Type", "text/html; charset=iso-8859-1")])])
    assert main(["l1.warc.gz"]) == 0
    assert "café crème" in text_of(tmp_path / "l1.pdf")


def test_printing_an_imported_file_uses_no_network(tmp_path, monkeypatch, capsys):
    # e.test does not resolve, so anything printed came from the file
    monkeypatch.chdir(tmp_path)
    write_warc(tmp_path / "n.warc.gz", [
        dict(url="https://e.test/", date=D1,
             body=page("Home", "Home", '<img src="/gone.png" alt=""><p>Body text</p>')),
        dict(url="https://e.test/s.css", date=D1, headers=CSS, body=css("rgb(255, 0, 0)"))])
    assert main(["n.warc.gz", "--verbose"]) == 0
    out = capsys.readouterr().out
    assert "not in the archive: https://e.test/gone.png" in out
    assert "not in the archive: https://e.test/s.css" not in out
    assert colour_of(tmp_path / "n.pdf", "Home") == RED
