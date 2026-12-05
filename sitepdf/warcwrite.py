"""Write an archive's stored responses as WARC records.

One response record per redirect, file version and page version. A body that
was already written is a revisit record that points at the first one. A
request record follows a response only when the request's headers were
stored: nothing is made up for rows from before they were.
"""
import http
import io
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urldefrag, urlsplit

from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

from sitepdf.archive import Archive
from sitepdf.headers import pairs
from sitepdf.sidecar import Selection

ROLL_BYTES = 1_000_000_000  # a new WARC file starts once one passes this size

# describe the transfer, not the stored body, which is decoded
NOT_WRITTEN = {"content-length", "content-encoding", "transfer-encoding"}

DESCRIPTION = (
    "Bodies are stored decoded; Content-Length is rewritten and Content-Encoding and "
    "Transfer-Encoding are left out. The HTTP version is not known and is written as "
    "1.1. Redirects of files are not recorded: a file is stored under the URL that was "
    "requested. Only GET responses with status 200 are stored for pages. Cookies and "
    "authorization headers are not stored.")


def warc_date(iso: str) -> str:
    """An archive time, e.g. 2026-11-01T10:00:00+00:00, as a WARC date in UTC."""
    when = datetime.fromisoformat(iso)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class PageLine:
    """One page version, for the WACZ's list of pages."""
    id: str
    url: str
    ts: str
    title: str | None


@dataclass
class Written:
    paths: list[Path] = field(default_factory=list)
    pages: list[PageLine] = field(default_factory=list)
    responses: int = 0
    revisits: int = 0
    requests: int = 0
    redirects: int = 0


def _reason(status: int) -> str:
    try:
        return http.HTTPStatus(status).phrase
    except ValueError:
        return ""


def _response_headers(stored: list, length: int) -> list[tuple[str, str]]:
    kept = [(n, v) for n, v in stored if n.lower() not in NOT_WRITTEN]
    return kept + [("Content-Length", str(length))]


def _request_id(record_id: str) -> str:
    """The same ID on every export, without storing one."""
    return f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, record_id + '#request')}"


class _Files:
    """The WARC files of one export; a new one starts when the current is full."""

    def __init__(self, folder: Path, software: str, roll_bytes: int, out: Written,
                 source: str | None = None):
        self.folder, self.software, self.roll_bytes, self.out = (
            folder, software, roll_bytes, out)
        self.source = source
        self.handle = None
        self.writer: WARCWriter | None = None
        self._open()

    def _open(self) -> None:
        path = self.folder / f"data-{len(self.out.paths):05d}.warc.gz"
        self.out.paths.append(path)
        self.handle = open(path, "wb")
        self.writer = WARCWriter(self.handle, gzip=True)
        self.writer.write_record(self.writer.create_warcinfo_record(path.name, {
            "software": self.software, "format": "WARC File Format 1.0",
            "description": DESCRIPTION,
            **({"source": self.source} if self.source else {})}))

    def write(self, record) -> None:
        self.writer.write_record(record)

    def roll_if_full(self) -> None:
        """Between a response and the next, never between a response and its request."""
        if self.handle.tell() > self.roll_bytes:
            self.handle.close()
            self._open()

    def close(self) -> None:
        self.handle.close()


class _Exporter:
    def __init__(self, archive: Archive, files: _Files, out: Written):
        self.archive, self.files, self.out = archive, files, out
        # body SHA-256 -> (URL, WARC date, payload digest) of the record that holds it
        self.first: dict[str, tuple[str, str, str]] = {}

    def answer(self, *, url: str, when: str, record_id: str, status: int,
               headers: list, sha256: str | None, request_headers: list | None) -> None:
        date = warc_date(when)
        seen = self.first.get(sha256) if sha256 is not None else None
        if sha256 is None:
            body, length = b"", 0
        elif seen is None:
            body = self.archive.get_blob(sha256)
            length = len(body)
        else:
            # a revisit holds no body; its length is known without reading it
            body, length = b"", self.archive.blob_size(sha256)
        http_headers = StatusAndHeaders(f"{status} {_reason(status)}".strip(),
                                        _response_headers(headers, length),
                                        protocol="HTTP/1.1")
        extra = {"WARC-Record-ID": f"<{record_id}>", "WARC-Date": date}
        writer = self.files.writer
        if seen is None:
            record = writer.create_warc_record(url, "response", payload=io.BytesIO(body),
                                               http_headers=http_headers,
                                               warc_headers_dict=extra)
            writer.ensure_digest(record, block=False, payload=True)
            if sha256 is not None:
                digest = record.rec_headers.get_header("WARC-Payload-Digest")
                self.first[sha256] = (url, date, digest)
            self.out.responses += 1
        else:
            first_url, first_date, digest = seen
            record = writer.create_revisit_record(url, digest, first_url, first_date,
                                                  http_headers=http_headers,
                                                  warc_headers_dict=extra)
            self.out.revisits += 1
        self.files.write(record)
        if request_headers is not None:
            self.request(url, date, record_id, request_headers)
        self.files.roll_if_full()

    def request(self, url: str, date: str, record_id: str, headers: list) -> None:
        parts = urlsplit(url)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        # a request line is ASCII; a URL stored with other characters is escaped
        target = quote(target, safe="/?&=%:@+,;~!$'()*[]-._")
        sent = [(n, v) for n, v in headers]
        if not any(n.lower() == "host" for n, _ in sent):
            sent.insert(0, ("Host", parts.netloc))
        record = self.files.writer.create_warc_record(
            url, "request",
            # warcio splits a request line into its method and the rest itself
            http_headers=StatusAndHeaders(f"GET {target} HTTP/1.1", sent,
                                          is_http_request=True),
            warc_headers_dict={"WARC-Record-ID": f"<{_request_id(record_id)}>",
                               "WARC-Date": date,
                               "WARC-Concurrent-To": f"<{record_id}>"})
        self.files.write(record)
        self.out.requests += 1


def write_warcs(archive: Archive, folder: Path, selection: Selection, *, software: str,
                source: str | None = None, roll_bytes: int = ROLL_BYTES) -> Written:
    """Write the selected rows into data-NNNNN.warc.gz files in folder.

    Every row must have a record ID: call Archive.fill_record_ids first.
    Rows are read one at a time and each body once, so memory does not grow
    with the archive.
    """
    folder.mkdir(parents=True, exist_ok=True)
    out = Written()
    files = _Files(folder, software, roll_bytes, out, source)
    export = _Exporter(archive, files, out)
    db = archive.db
    try:
        if selection.everything:
            for row in archive.redirects():
                export.answer(url=row.request_url, when=row.first_seen,
                              record_id=row.record_id, status=row.status_code,
                              headers=row.headers, sha256=None, request_headers=None)
                out.redirects += 1
        for r in db.execute("SELECT av.*, a.url AS url FROM asset_version av"
                            " JOIN asset a ON a.id = av.asset_id"
                            " WHERE av.sha256 IS NOT NULL"
                            " ORDER BY av.fetched_at, av.id"):
            if selection.file_ids is not None and r["id"] not in selection.file_ids:
                continue
            export.answer(url=r["url"], when=r["fetched_at"], record_id=r["record_id"],
                          status=r["status_code"],
                          headers=pairs(json.loads(r["headers_json"])),
                          sha256=r["sha256"],
                          request_headers=_loads(r["request_headers_json"]))
        for r in db.execute("SELECT * FROM page_version"
                            " ORDER BY captured_at, id"):
            if selection.version_ids is not None and r["id"] not in selection.version_ids:
                continue
            url = r["request_url"] or urldefrag(r["final_url"]).url
            headers = _loads(r["headers_json"])
            if headers is None:
                # a version from before headers were stored: only its type is known
                headers = [["Content-Type", r["content_type"] or "text/html; charset=utf-8"]]
            export.answer(url=url, when=r["captured_at"], record_id=r["record_id"],
                          status=r["status_code"] or 200, headers=headers,
                          sha256=r["html_sha256"],
                          request_headers=_loads(r["request_headers_json"]))
            out.pages.append(PageLine(id=r["record_id"].rsplit(":", 1)[-1], url=url,
                                      ts=warc_date(r["captured_at"]), title=r["title"]))
    finally:
        files.close()
    return out


def _loads(text: str | None):
    return None if text is None else json.loads(text)
