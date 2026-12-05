"""A topic from a wiki ZIM, printed offline: no server is started in this file."""
from pathlib import Path

import pymupdf
import pytest

from site_pdf import main
from tests.integration.test_archive_end_to_end import QUIET
from tests.integration.test_import_print import summary, text_of
from tests.zim_fixture import PNG, article, category, write_zim

pytestmark = pytest.mark.integration

W = "https://en.wikipedia.org/wiki/"


def build(path: Path) -> Path:
    return write_zim(path, [
        article("Alpha", "Alpha", "alpha body text on the alpha subject",
                links=["Beta", "Bee", "Gamma"], categories=["Alpha subject"],
                images=["_assets_/x/dot.png"]),
        article("Beta", "Beta", "beta body text, also on the alpha subject",
                links=["Alpha"], categories=["Alpha subject"]),
        article("Gamma", "Gamma", "gamma body text about something else"),
        category("Alpha subject", members=["Alpha", "Beta"]),
        ("_mw_/site.css", "", "text/css", "h1{color:#ff0000}"),
        ("_assets_/x/dot.png", "", "image/png", PNG),
    ], redirects=[("Bee", "Bee", "Beta")], main="Alpha")


def test_a_topic_prints_offline_with_bookmarks_images_and_internal_links(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    build(tmp_path / "w.zim")
    assert main(["topic", "alpha subject", "--zim", "w.zim", "--start", "Alpha", *QUIET]) == 0
    pdf = tmp_path / "alpha-subject.pdf"
    pages, toc, links = summary(pdf)
    assert [title for _, title, _ in toc] == ["Alpha", "Beta"]
    assert len(links) >= 3                       # Alpha->Beta, Alpha->Bee->Beta, Beta->Alpha
    text = text_of(pdf)
    assert "alpha body text" in text and "beta body text" in text
    assert "gamma body text" not in text
    with pymupdf.open(str(pdf)) as doc:
        assert any(page.get_images() for page in doc)
        outside = [link["uri"] for page in doc for link in page.get_links()
                   if link["kind"] == pymupdf.LINK_URI]
    assert W + "Gamma" in outside


def test_an_edited_list_prints_in_its_order(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    build(tmp_path / "w.zim")
    (tmp_path / "mine.txt").write_text(f"{W}Gamma\n{W}Alpha\n", encoding="utf-8")
    assert main(["topic", "--pages", "mine.txt", "--zim", "w.zim", *QUIET]) == 0
    assert [title for _, title, _ in summary(tmp_path / "mine.pdf")[1]] == ["Gamma", "Alpha"]
