"""Read WARC and WACZ files as decoded response records.

A WARC holds what a crawler saw on the wire. The import wants what the page
needs: the address, the date, the status, the headers and the body with its
content and transfer encoding removed. Records that are not answers to a GET
over http or https are counted and left out.
"""
import hashlib
import json
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import brotli
from warcio.archiveiterator import ArchiveIterator
from warcio.bufferedreaders import BufferedReader
from warcio.exceptions import ArchiveLoadFailed

from sitepdf.headers import stored_response_pairs

SUFFIXES = (".warc.gz", ".warc", ".wacz", ".zim")
CHUNK = 64 * 1024
# the body is stored decoded, so the headers that describe its wire form go
ENCODING_HEADERS = frozenset({"content-encoding", "transfer-encoding", "content-length"})
# a page list comes from someone else's file: neither one line nor the list may
# grow without limit. Crawlers put a page's text on its line, so lines can be long.
MAX_PAGE_LINE = 16 * 1024 * 1024
MAX_LISTED_PAGES = 2_000_000
OTHER_TYPES = frozenset({"resource", "metadata", "conversion"})


class BadArchiveFile(Exception):
    """The file cannot be read as a WARC or WACZ, or ends early. The message names it."""


@dataclass
class Record:
    record_id: str
    url: str
    date: str  # in the archive's form
    status: int
    headers: list
    body: bytes | None  # None when too large
    too_large: bool = False
    sha256: str | None = None


@dataclass
class ReadStats:
    responses: int = 0
    revisits: int = 0
    unresolved_revisits: int = 0
    non_get: int = 0
    partial: int = 0
    other_records: int = 0
    not_http: int = 0
    not_modified: int = 0


@dataclass(frozen=True)
class ListedPage:
    url: str
    title: str | None
    ts: str | None


def is_archive_file(name: str) -> bool:
    """True for a .wacz, .warc or .warc.gz file name; a URL is never one."""
    return "://" not in name and name.lower().endswith(SUFFIXES)


def stem(path: Path) -> str:
    name = path.name
    for suffix in SUFFIXES:
        if name.lower().endswith(suffix):
            return name[: -len(suffix)]
    return path.stem


def archive_date(text: str) -> str:
    """A WARC date in the form the archive stores: UTC, whole seconds, +00:00."""
    when = datetime.fromisoformat(text.strip())
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


def _is_wacz(source: Path) -> bool:
    return source.name.lower().endswith(".wacz")


@contextmanager
def _zip(source: Path):
    try:
        with zipfile.ZipFile(source) as z:
            yield z
    except zipfile.BadZipFile as exc:
        raise BadArchiveFile(f"{source.name} cannot be read as a WACZ file: {exc}") from exc


@contextmanager
def member(source: Path, name: str):
    """A binary stream of one file inside a WACZ."""
    with _zip(source) as z, z.open(name) as stream:
        yield stream


def _names(source: Path) -> list[str]:
    with _zip(source) as z:
        return z.namelist()


def has_sidecar(source: Path) -> bool:
    """True for a WACZ this tool exported: it holds the archive's own rows."""
    return _is_wacz(source) and "sitepdf/site.json" in _names(source)


def listed_pages(source: Path) -> list[ListedPage] | None:
    """The pages a WACZ lists, in order; None for a WARC or a WACZ without a page list."""
    if not _is_wacz(source):
        return None
    names = _names(source)
    if "pages/pages.jsonl" not in names:
        return None
    pages = []
    for name in ("pages/pages.jsonl", "pages/extraPages.jsonl"):
        if name not in names:
            continue
        with member(source, name) as stream:
            for line in lines(stream, MAX_PAGE_LINE):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("url"), str):
                    if len(pages) >= MAX_LISTED_PAGES:
                        raise BadArchiveFile(
                            f"{source.name} lists more than {MAX_LISTED_PAGES} pages.")
                    pages.append(ListedPage(row["url"], row.get("title") or None,
                                            row.get("ts") or None))
    return pages


def lines(stream, limit: int):
    """The lines of a stream no longer than limit bytes; a longer one is read past, not kept."""
    while True:
        line = stream.readline(limit + 1)
        if not line:
            return
        if len(line) <= limit or line.endswith(b"\n") and len(line) == limit + 1:
            yield line
            continue
        while line and not line.endswith(b"\n"):
            line = stream.readline(limit + 1)


class _Records(ArchiveIterator):
    """warcio stops quietly at a gzip member that is cut off; this remembers that it was."""
    cut_off = False

    def close(self):
        decompressor = getattr(self.reader, "decompressor", None)
        if decompressor is not None and not getattr(decompressor, "eof", True):
            self.cut_off = True
        super().close()


def _streams(source: Path):
    """(name for messages, open stream) for each WARC in the source, in name order."""
    if not _is_wacz(source):
        with open(source, "rb") as stream:
            yield source.name, stream
        return
    with _zip(source) as z:
        for name in sorted(n for n in z.namelist()
                           if n.startswith("archive/") and n.lower().endswith(SUFFIXES[:2])):
            with z.open(name) as stream:
                yield f"{source.name} ({name})", stream


def _raw_records(source: Path):
    """Every WARC record of the source; the caller reads a record before asking for the next."""
    try:
        for name, stream in _streams(source):
            records = _Records(stream)
            for record in records:
                yield record
                # read the rest here, to see whether the file holds all of it
                while record.raw_stream.read(CHUNK):
                    pass
                if getattr(record.raw_stream, "limit", 0) > 0:
                    raise BadArchiveFile(f"{name} ends early: the file is cut off.")
            if records.cut_off:
                raise BadArchiveFile(f"{name} ends early: the file is cut off.")
    except (ArchiveLoadFailed, EOFError, zlib.error, zipfile.BadZipFile) as exc:
        raise BadArchiveFile(f"{source.name} cannot be read as a WARC file: {exc}") from exc


def _record_id(record, header: str = "WARC-Record-ID") -> str | None:
    value = record.rec_headers.get_header(header)
    return value.strip().strip("<>") if value else None


def _non_get_ids(source: Path) -> set[str]:
    """IDs that tie a response to a request that was not a GET, from either side."""
    ids = set()
    for record in _raw_records(source):
        if record.rec_type != "request" or record.http_headers is None:
            continue
        if (record.http_headers.protocol or "").upper() == "GET":
            continue
        for value in (_record_id(record), _record_id(record, "WARC-Concurrent-To")):
            if value:
                ids.add(value)
    return ids


def _read_up_to(stream, limit: int) -> bytes:
    """At most limit bytes of the stream."""
    parts, size = [], 0
    while size < limit:
        part = stream.read(min(CHUNK, limit - size))
        if not part:
            break
        parts.append(part)
        size += len(part)
    return b"".join(parts)


def _unbrotli(packed: bytes, limit: int) -> bytes:
    """At most limit bytes of a brotli body; the bytes as they are when it is not brotli."""
    decoder, out, data = brotli.Decompressor(), bytearray(), packed
    try:
        while len(out) < limit and not decoder.is_finished():
            if not data and decoder.can_accept_more_data():
                break
            out += decoder.process(data, output_buffer_limit=CHUNK)
            data = b""
    except brotli.error:
        return packed
    return bytes(out)


def _body(record, max_size: int) -> bytes | None:
    """The decoded body, or None when it is larger than max_size."""
    encoding = (record.http_headers.get_header("Content-Encoding") or "").strip().lower()
    # warcio removes chunking, gzip and deflate; brotli only with a library we do not use
    data = _read_up_to(record.content_stream(), max_size + 1)
    if encoding == "br" and "br" not in BufferedReader.get_supported_decompressors():
        if len(data) > max_size:
            return None
        data = _unbrotli(data, max_size + 1)
    return None if len(data) > max_size else data


def _headers(record) -> list[list[str]]:
    return [pair for pair in stored_response_pairs(record.http_headers.headers)
            if pair[0].lower() not in ENCODING_HEADERS]


def read_records(source: Path, *, max_size: int, stats: ReadStats,
                 remember=None, recall=None) -> Iterator[Record]:
    """The GET responses of a WARC or WACZ over http(s), decoded, in file order.

    A revisit is given the body of the response it refers to, when that came
    earlier in this read. remember(sha256, body, content_type) is called once
    for each new body and recall(sha256) gives it back; without them the
    bodies are kept in memory.
    """
    if remember is None or recall is None:
        kept: dict[str, bytes] = {}

        def remember(sha, body, content_type):
            kept[sha] = body

        recall = kept.__getitem__
    non_get = _non_get_ids(source)
    known: set[str] = set()
    by_address: dict[tuple[str, str], str] = {}
    by_digest: dict[str, str] = {}
    for record in _raw_records(source):
        kind = record.rec_type
        if kind in OTHER_TYPES:
            stats.other_records += 1
            continue
        if kind not in ("response", "revisit"):
            continue
        url = record.rec_headers.get_header("WARC-Target-URI") or ""
        url = url.strip().strip("<>")
        if not url.lower().startswith(("http://", "https://")) or record.http_headers is None:
            stats.not_http += 1
            continue
        if _record_id(record) in non_get or _record_id(record, "WARC-Concurrent-To") in non_get:
            stats.non_get += 1
            continue
        try:
            status = int(record.http_headers.get_statuscode())
            date = archive_date(record.rec_headers.get_header("WARC-Date") or "")
        except ValueError:
            stats.other_records += 1
            continue
        if status == 206:
            stats.partial += 1
            continue
        if status == 304:
            # "you already have it": says nothing about the file, and holds no body
            stats.not_modified += 1
            continue
        digest = record.rec_headers.get_header("WARC-Payload-Digest")
        made = Record(_record_id(record) or "", url, date, status, _headers(record), None)
        if kind == "revisit":
            refers = record.rec_headers.get_header("WARC-Refers-To-Target-URI")
            when = record.rec_headers.get_header("WARC-Refers-To-Date")
            sha = None
            if refers and when:
                try:
                    sha = by_address.get((refers.strip().strip("<>"), archive_date(when)))
                except ValueError:
                    sha = None
            sha = sha or by_digest.get(digest or "")
            if sha is None:
                stats.unresolved_revisits += 1
                continue
            made.body, made.sha256 = recall(sha), sha
            stats.revisits += 1
            yield made
            continue
        body = _body(record, max_size)
        stats.responses += 1
        if body is None:
            made.too_large = True
            yield made
            continue
        sha = hashlib.sha256(body).hexdigest()
        if sha not in known:
            known.add(sha)
            remember(sha, body, record.http_headers.get_header("Content-Type") or "")
        by_address[(url, date)] = sha
        if digest:
            by_digest[digest] = sha
        made.body, made.sha256 = body, sha
        yield made
