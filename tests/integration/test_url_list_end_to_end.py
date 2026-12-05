"""A .txt list of pages is captured and printed in the list's order, with no crawling."""
from collections import Counter
from pathlib import Path

import pymupdf
import pytest

from site_pdf import main
from tests.integration.test_archive_end_to_end import QUIET, Server

pytestmark = pytest.mark.integration


def page(title: str, links: str = "") -> str:
    return f"<html><head><title>{title}</title></head><body><h1>{title}</h1>{links}</body></html>"


def test_list_order_titles_and_no_crawl(tmp_path: Path, monkeypatch):
    root = tmp_path / "site"
    root.mkdir()
    (root / "a.html").write_text(page("Page A", '<a href="c.html">to C</a>'), encoding="utf-8")
    (root / "b.html").write_text(page("Page B", '<a href="a.html">to A</a>'), encoding="utf-8")
    (root / "c.html").write_text(page("Page C"), encoding="utf-8")
    server = Server(root)
    monkeypatch.chdir(tmp_path)  # archives/, work/ and the PDF land here
    listing = tmp_path / "reading.txt"
    listing.write_text(f"# two pages\n{server.base}/b.html  Second page first\n"
                       f"{server.base}/a.html\n", encoding="utf-8")
    try:
        assert main([str(listing), *QUIET]) == 0
        visited = Counter(path for path, _ in server.take())
    finally:
        server.stop()
    assert visited["/c.html"] == 0  # A links to C, but C is not listed
    assert (tmp_path / "archives" / "reading.sqlite").is_file()
    with pymupdf.open(str(tmp_path / "reading.pdf")) as doc:
        assert [t[1] for t in doc.get_toc()] == ["Second page first", "Page A"]
        # B's link to A is a jump inside the PDF; A's link to C stays a web link
        kinds = {link["kind"] for link in doc[0].get_links()}
        assert pymupdf.LINK_GOTO in kinds


def test_a_list_on_two_sites_is_refused(tmp_path: Path, capsys):
    listing = tmp_path / "mixed.txt"
    listing.write_text("https://e.com/a\nhttps://other.com/b\n", encoding="utf-8")
    assert main(["sync", str(listing)]) == 2
    assert "one site" in capsys.readouterr().out
