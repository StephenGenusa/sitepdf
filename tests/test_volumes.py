import re
from pathlib import Path

import pymupdf
import pytest

from sitepdf.manifest import PageEntry
from sitepdf.volumes import pack_volumes, write_volumes
from site_pdf import parse_args

BASE = "https://example.org/wiki/"


def make_pdf(path: Path, texts: list[str], links: tuple[str, ...] = ()) -> None:
    doc = pymupdf.open()
    for text in texts:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    for i, uri in enumerate(links):
        doc[0].insert_link({"kind": pymupdf.LINK_URI, "uri": uri,
                            "from": pymupdf.Rect(72, 100 + 30 * i, 200, 120 + 30 * i)})
    doc.save(str(path))
    doc.close()


def sample(work: Path, links: dict[str, tuple[str, ...]] | None = None):
    """Three year headings, each with one two-page article."""
    entries = []
    for year, name in (("963", "A"), ("1000", "B"), ("1001", "C")):
        entries.append(PageEntry(len(entries), year, 1, None))
        make_pdf(work / f"{name}.pdf", [f"{name} one", f"{name} two"],
                 (links or {}).get(name, ()))
        entries.append(PageEntry(len(entries), name, 2, BASE + name,
                                 status="rendered", pdf_name=f"{name}.pdf"))
    return entries


def size(work: Path, *names: str) -> int:
    return sum((work / f"{n}.pdf").stat().st_size for n in names)


def links_of(path: Path):
    with pymupdf.open(str(path)) as doc:
        return [link for page in doc for link in page.get_links()]


def test_years_are_packed_in_order_up_to_the_size_limit(tmp_path):
    entries = sample(tmp_path)
    volumes = pack_volumes(entries, tmp_path, size(tmp_path, "A", "B") + 10)
    assert [label for label, _ in volumes] == ["vol01-963-1000", "vol02-1001"]
    assert [e.title for e in volumes[1][1]] == ["1001", "C"]


def test_a_year_larger_than_the_limit_is_split_and_keeps_its_heading(tmp_path):
    entries = sample(tmp_path)[:2]
    make_pdf(tmp_path / "D.pdf", ["D"])
    entries.append(PageEntry(2, "D", 2, BASE + "D", status="rendered", pdf_name="D.pdf"))
    volumes = pack_volumes(entries, tmp_path, 1)
    assert [[e.title for e in part] for _, part in volumes] == [["963", "A"], ["963", "D"]]


def test_links_between_volumes_open_the_other_file_at_the_page(tmp_path):
    entries = sample(tmp_path, {"A": (BASE + "C",)})
    result = write_volumes(entries, tmp_path, tmp_path / "out" / "w.pdf",
                           size(tmp_path, "A", "B") + 10)
    first, second = (tmp_path / "out" / "w-vol01-963-1000.pdf",
                     tmp_path / "out" / "w-vol02-1001.pdf")
    assert first.exists() and second.exists()
    [link] = links_of(first)
    assert (link["kind"], link["file"], link["page"]) == (pymupdf.LINK_GOTOR,
                                                          second.name, 0)
    assert result["cross_links"] == 1
    assert result["links_rewritten"] == 0
    assert result["missing_links"] == []


def test_an_anchor_in_another_volume_lands_where_it_would_in_one_pdf(tmp_path):
    entries = sample(tmp_path, {"A": (BASE + "C#sec", BASE + "B#sec")})
    # give B and C a named destination "sec" on their second page, as Chromium does
    for name in ("B", "C"):
        with pymupdf.open(str(tmp_path / f"{name}.pdf")) as doc:
            doc.xref_set_key(doc.pdf_catalog(), "Dests",
                             f"<</sec [{doc.page_xref(1)} 0 R /XYZ 30 500 0]>>")
            doc.save(str(tmp_path / f"{name}.tmp"))
        (tmp_path / f"{name}.tmp").replace(tmp_path / f"{name}.pdf")
    write_volumes(entries, tmp_path, tmp_path / "w.pdf", size(tmp_path, "A", "B") + 10)

    with pymupdf.open(str(tmp_path / "w-vol01-963-1000.pdf")) as doc:
        raw = [doc.xref_object(link["xref"], compressed=True)
               for link in doc[0].get_links()]
    points = [re.search(r"/XYZ ?([\d.]+) ([\d.]+)", text).groups() for text in raw]
    assert len(points) == 2
    assert points[0] == points[1]  # to C in the other file, to B in this one
    assert any("/GoToR" in text for text in raw)


def test_index_lists_every_article_and_links_into_the_volumes(tmp_path):
    entries = sample(tmp_path)
    entries[1].title, entries[1].in_sidebar = "Polish–Veletian War", True
    write_volumes(entries, tmp_path, tmp_path / "w.pdf", size(tmp_path, "A", "B") + 10)
    index = tmp_path / "w-index.pdf"
    with pymupdf.open(str(index)) as doc:
        text = "".join(page.get_text() for page in doc)
    assert "963" in text and "Polish–Veletian War" in text
    assert [(l["file"], l["page"]) for l in links_of(index)] == [
        ("w-vol01-963-1000.pdf", 0), ("w-vol01-963-1000.pdf", 2),
        ("w-vol02-1001.pdf", 0)]


def test_a_long_index_runs_over_several_pages(tmp_path):
    make_pdf(tmp_path / "A.pdf", ["A"])
    entries = [PageEntry(i, f"T{i}", 1, f"{BASE}{i}", status="rendered",
                         pdf_name="A.pdf") for i in range(120)]
    write_volumes(entries, tmp_path, tmp_path / "w.pdf", 10**9)
    assert len(links_of(tmp_path / "w-index.pdf")) == 120


def test_volume_size_is_in_megabytes_and_excludes_split():
    assert parse_args(["render", "x.txt", "--volume-size", "1000"]).volume_size == 1000
    with pytest.raises(SystemExit):
        parse_args(["render", "x.txt", "--volume-size", "1", "--split", "year"])
    with pytest.raises(SystemExit):
        parse_args(["render", "x.txt", "--volume-size", "0"])
