"""Package WARC files as a WACZ: a zip with an index, a list of pages and a manifest.

Layout (WACZ 1.1.1):
    archive/data-NNNNN.warc.gz   the records, stored without zip compression so
                                 a reader can seek to one record
    indexes/index.cdx            sorted CDXJ index of the records
    pages/pages.jsonl            the pages, one JSON object per line
    sitepdf/...                  this tool's own rows (see sidecar.py)
    datapackage.json             every file above with its SHA-256 and size
    datapackage-digest.json      the SHA-256 of datapackage.json
"""
import hashlib
import json
import warnings
import zipfile
from pathlib import Path

from sitepdf.warcwrite import PageLine

WACZ_VERSION = "1.1.1"
CHUNK = 1024 * 1024


def write_index(warcs: list[Path], out: Path) -> int:
    """Write a sorted CDXJ index of the WARC files; return its number of lines."""
    with warnings.catch_warnings():
        # the surt package it uses has regular expressions Python 3.14 warns about
        warnings.simplefilter("ignore", SyntaxWarning)
        from cdxj_indexer.main import main as cdxj_main
        cdxj_main(["--sort", "-o", str(out), *(str(p) for p in warcs)])
    with open(out, "rb") as index:
        return sum(1 for _ in index)


def write_pages(pages: list[PageLine], out: Path) -> None:
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"format": "json-pages-1.0", "id": "pages",
                            "title": "All Pages"}) + "\n")
        for page in pages:
            line = {"id": page.id, "url": page.url, "ts": page.ts}
            if page.title is not None:
                line["title"] = page.title
            f.write(json.dumps(line, ensure_ascii=False) + "\n")


def _add(z: zipfile.ZipFile, name: str, source: Path, compression: int) -> dict:
    """Copy a file into the zip in pieces; return its manifest entry."""
    digest, size = hashlib.sha256(), 0
    info = zipfile.ZipInfo.from_file(source, name)
    info.compress_type = compression
    with open(source, "rb") as src, z.open(info, "w", force_zip64=True) as dest:
        while chunk := src.read(CHUNK):
            digest.update(chunk)
            size += len(chunk)
            dest.write(chunk)
    return {"name": name.rsplit("/", 1)[-1], "path": name,
            "hash": f"sha256:{digest.hexdigest()}", "bytes": size}


def _unique_names(resources: list[dict]) -> None:
    """A manifest's resource names must differ: sitepdf/pages.jsonl is not pages.jsonl."""
    seen: set[str] = set()
    for resource in resources:
        if resource["name"] in seen:
            resource["name"] = resource["path"].replace("/", "-")
        seen.add(resource["name"])


def write_wacz(output: Path, *, warcs: list[Path], index: Path, pages: Path,
               extra: list[tuple[str, Path]], title: str, main_url: str,
               main_date: str, software: str, created: str,
               source: str | None = None) -> None:
    """Zip the parts as a WACZ. extra is (path in the zip, file) pairs."""
    with zipfile.ZipFile(output, "w", allowZip64=True) as z:
        resources = [_add(z, f"archive/{p.name}", p, zipfile.ZIP_STORED) for p in warcs]
        resources.append(_add(z, "indexes/index.cdx", index, zipfile.ZIP_DEFLATED))
        resources.append(_add(z, "pages/pages.jsonl", pages, zipfile.ZIP_DEFLATED))
        resources += [_add(z, name, path, zipfile.ZIP_DEFLATED) for name, path in extra]
        _unique_names(resources)
        package = json.dumps({
            "profile": "data-package", "wacz_version": WACZ_VERSION, "title": title,
            "created": created, "software": software, "mainPageUrl": main_url,
            "mainPageDate": main_date, **({"source": source} if source else {}),
            "resources": resources},
            indent=2, ensure_ascii=False).encode("utf-8")
        z.writestr("datapackage.json", package, zipfile.ZIP_DEFLATED)
        z.writestr("datapackage-digest.json", json.dumps({
            "path": "datapackage.json",
            "hash": f"sha256:{hashlib.sha256(package).hexdigest()}"}, indent=2),
            zipfile.ZIP_DEFLATED)
