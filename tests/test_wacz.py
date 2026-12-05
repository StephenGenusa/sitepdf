import hashlib
import io
import json
import re
import warnings
import zipfile
from pathlib import Path

import pytest
from warcio.archiveiterator import ArchiveIterator

from sitepdf import sidecar
from sitepdf.archive import open_archive
from sitepdf.wacz import write_index, write_pages, write_wacz
from sitepdf.warcwrite import write_warcs
from tests.interchange_fixture import CSS, make_archive


@pytest.fixture
def built(tmp_path: Path):
    make_archive(tmp_path / "a.sqlite")
    with open_archive(tmp_path / "a.sqlite") as archive:
        archive.fill_record_ids()
        chosen = sidecar.select(archive, latest=False)
        work = tmp_path / "work"
        written = write_warcs(archive, work, chosen, software="sitepdf 0.1.0",
                              roll_bytes=600)
        index, pages = work / "index.cdx", work / "pages.jsonl"
        lines = write_index(written.paths, index)
        write_pages(written.pages, pages)
        extra = sidecar.write(archive, work / "sitepdf", chosen, latest=False)
        out = tmp_path / "site.wacz"
        write_wacz(out, warcs=written.paths, index=index, pages=pages, extra=extra,
                   title="e.com docs", main_url="https://e.com/docs/a",
                   main_date="2026-11-08T10:00:00Z", software="sitepdf 0.1.0",
                   created="2026-12-04T00:00:00Z")
    return out, written, lines


def index_lines(out: Path) -> list[str]:
    return zipfile.ZipFile(out).read("indexes/index.cdx").decode("utf-8").splitlines()


def test_the_index_has_a_line_per_response_and_revisit(built):
    out, written, lines = built
    assert lines == written.responses + written.revisits
    text = index_lines(out)
    assert len(text) == lines and text == sorted(text)
    entry = json.loads(text[0].split(" ", 2)[2])
    assert re.fullmatch(r"data-\d{5}\.warc\.gz", entry["filename"])
    assert {"url", "offset", "length", "status"} <= set(entry)
    assert len(written.paths) > 1
    assert {json.loads(t.split(" ", 2)[2])["filename"] for t in text} <= {
        p.name for p in written.paths}


def test_an_index_offset_points_at_its_record(built):
    out, _, _ = built
    z = zipfile.ZipFile(out)
    line = next(t for t in index_lines(out) if f'"{CSS}"' in t)
    entry = json.loads(line.split(" ", 2)[2])
    data = z.read("archive/" + entry["filename"])
    member = data[int(entry["offset"]):int(entry["offset"]) + int(entry["length"])]
    record = next(iter(ArchiveIterator(io.BytesIO(member))))
    assert record.rec_headers.get_header("WARC-Target-URI") == CSS


def test_warcs_are_stored_and_the_manifest_matches_the_files(built):
    out, written, _ = built
    z = zipfile.ZipFile(out)
    names = z.namelist()
    assert names[-2:] == ["datapackage.json", "datapackage-digest.json"]
    assert names[:len(written.paths)] == [f"archive/{p.name}" for p in written.paths]
    assert "indexes/index.cdx" in names and "pages/pages.jsonl" in names
    assert "sitepdf/site.json" in names and "sitepdf/pins.jsonl" in names
    for info in z.infolist():
        stored = info.compress_type == zipfile.ZIP_STORED
        assert stored == info.filename.startswith("archive/"), info.filename
    package = json.loads(z.read("datapackage.json"))
    assert package["profile"] == "data-package" and package["wacz_version"] == "1.1.1"
    assert package["mainPageUrl"] == "https://e.com/docs/a"
    assert package["mainPageDate"] == "2026-11-08T10:00:00Z"
    assert (package["title"], package["software"], package["created"]) == (
        "e.com docs", "sitepdf 0.1.0", "2026-12-04T00:00:00Z")
    assert [r["path"] for r in package["resources"]] == names[:-2]
    for r in package["resources"]:
        body = z.read(r["path"])
        assert r["bytes"] == len(body)
        assert r["hash"] == "sha256:" + hashlib.sha256(body).hexdigest()
    resource_names = [r["name"] for r in package["resources"]]
    assert len(set(resource_names)) == len(resource_names)   # the validator requires it
    assert {"pages.jsonl", "sitepdf-pages.jsonl", "index.cdx"} <= set(resource_names)
    digest = json.loads(z.read("datapackage-digest.json"))
    assert digest == {"path": "datapackage.json", "hash": "sha256:" + hashlib.sha256(
        z.read("datapackage.json")).hexdigest()}


def test_pages_jsonl_keeps_non_ascii_titles(built):
    out, written, _ = built
    lines = zipfile.ZipFile(out).read("pages/pages.jsonl").decode("utf-8").splitlines()
    assert json.loads(lines[0]) == {"format": "json-pages-1.0", "id": "pages",
                                    "title": "All Pages"}
    assert len(lines) == 1 + len(written.pages)
    assert any("Ünï côdé" in line for line in lines)
    first = json.loads(lines[1])
    assert set(first) == {"id", "url", "ts", "title"}


def test_a_page_without_a_title_has_no_title_key(tmp_path):
    from sitepdf.warcwrite import PageLine
    write_pages([PageLine("i", "https://e.com/", "2026-11-08T10:00:00Z", None)],
                tmp_path / "p.jsonl")
    lines = (tmp_path / "p.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[1]) == {"id": "i", "url": "https://e.com/",
                                    "ts": "2026-11-08T10:00:00Z"}


def test_the_wacz_validator_accepts_it(built):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wacz_main = pytest.importorskip("wacz.main").main
        out, _, _ = built
        assert wacz_main(["validate", "-f", str(out)]) == 0


def _package(tmp_path, **kwargs):
    import zipfile
    (tmp_path / "i.cdx").write_text("", encoding="utf-8")
    (tmp_path / "p.jsonl").write_text("", encoding="utf-8")
    write_wacz(tmp_path / "s.wacz", warcs=[], index=tmp_path / "i.cdx",
               pages=tmp_path / "p.jsonl", extra=[], title="t", main_url="https://e.com/",
               main_date="2026-11-08T10:00:00Z", software="x",
               created="2026-12-04T00:00:00Z", **kwargs)
    with zipfile.ZipFile(tmp_path / "s.wacz") as z:
        return json.loads(z.read("datapackage.json"))


def test_a_source_note_is_in_the_package(tmp_path):
    note = "converted from ZIM a.zim (zimit 3.1.3, 2026-10-30)"
    assert _package(tmp_path, source=note)["source"] == note


def test_without_a_source_note_the_package_has_none(tmp_path):
    assert "source" not in _package(tmp_path)
