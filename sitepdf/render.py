"""Polite pauses and checks for printed page PDFs."""
import random
import time
from pathlib import Path

import pymupdf

def pause_between(delay: float, jitter: float,
                  rng=random.uniform, sleep=time.sleep) -> float:
    duration = max(0.0, delay * (1 + rng(-jitter, jitter)))
    sleep(duration)
    return duration


def verify_pdf(path: Path, min_bytes: int = 1024) -> bool:
    try:
        if not path.is_file() or path.stat().st_size < min_bytes:
            return False
        with pymupdf.open(str(path)) as doc:
            return doc.page_count >= 1
    except Exception:
        return False
