"""Sync a local site, then export it to a WACZ that a validator accepts."""
import json
import shutil
import warnings
import zipfile
from pathlib import Path

import pytest
from warcio.archiveiterator import ArchiveIterator

from site_pdf import main
from tests.integration.test_archive_end_to_end import FIXTURE, QUIET, Server

pytestmark = pytest.mark.integration


def records(wacz: Path) -> list[dict]:
    out = []
    with zipfile.ZipFile(wacz) as z:
        for name in sorted(n for n in z.namelist() if n.startswith("archive/")):
            with z.open(name) as f:
                for rec in ArchiveIterator(f):
                    http = rec.http_headers
                    out.append({
                        "type": rec.rec_type,
                        "url": rec.rec_headers.get_header("WARC-Target-URI"),
                        "headers": {n.lower(): v for n, v in http.headers} if http else {},
                        "body": rec.content_stream().read()})
    return out


def test_a_synced_site_exports_to_a_valid_wacz(tmp_path: Path):
    root = tmp_path / "site"
    shutil.copytree(FIXTURE, root)
    server = Server(root)
    url = server.base + "/index.html"
    archive, wacz = tmp_path / "site.sqlite", tmp_path / "site.wacz"
    try:
        assert main(["sync", url, "--archive", str(archive), *QUIET]) == 0
    finally:
        server.stop()
    assert main(["export", url, "--archive", str(archive), "--output", str(wacz)]) == 0

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wacz_main = pytest.importorskip("wacz.main").main
        assert wacz_main(["validate", "-f", str(wacz)]) == 0

    with zipfile.ZipFile(wacz) as z:
        lines = z.read("pages/pages.jsonl").decode("utf-8").splitlines()[1:]
    listed = {json.loads(line)["url"] for line in lines}
    assert listed == {f"{server.base}/{name}" for name in ("index.html", "a.html", "b.html")}

    recs = records(wacz)
    for page in listed:
        answers = [r for r in recs if r["url"] == page and r["type"] == "response"]
        asked = [r for r in recs if r["url"] == page and r["type"] == "request"]
        assert len(answers) == 1 and len(asked) == 1
        assert "cookie" not in asked[0]["headers"]
        assert answers[0]["headers"]["content-length"] == str(len(answers[0]["body"]))
    for name in ("logo.svg", "style.css", "app.js"):
        answers = [r for r in recs if r["url"] == f"{server.base}/{name}"
                   and r["type"] == "response"]
        assert len(answers) == 1
        assert answers[0]["body"] == (FIXTURE / name).read_bytes()
