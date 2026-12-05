from pathlib import Path

import pymupdf
import pytest

from sitepdf.render import pause_between, verify_pdf


def make_pdf(path: Path, text: str = "hello") -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    # enough distinct lines to clear verify_pdf's 1024-byte floor after compression
    for i in range(40):
        page.insert_text((72, 72 + i * 14), f"{text} line {i} {'x' * (i % 7)}")
    doc.save(str(path))
    doc.close()


def test_pause_between_computes_jittered_delay():
    slept = []
    dur = pause_between(3.0, 0.5, rng=lambda a, b: b, sleep=slept.append)
    assert dur == pytest.approx(4.5)
    assert slept == [pytest.approx(4.5)]
    dur = pause_between(3.0, 0.5, rng=lambda a, b: a, sleep=slept.append)
    assert dur == pytest.approx(1.5)


def test_verify_pdf(tmp_path: Path):
    good = tmp_path / "good.pdf"
    make_pdf(good)
    assert verify_pdf(good, min_bytes=100)
    assert not verify_pdf(tmp_path / "missing.pdf")
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"x" * 5000)
    assert not verify_pdf(junk, min_bytes=100)
