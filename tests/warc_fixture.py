"""Write small WARC and WACZ files as other tools would, for the import tests."""
import gzip as gziplib
import io
import json
import uuid
import zipfile

import brotli
from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

REASONS = {200: "OK", 206: "Partial Content", 301: "Moved Permanently", 302: "Found",
           404: "Not Found"}


def _encoded(body: bytes, encoding: str | None, headers: list) -> tuple[bytes, list]:
    if encoding == "gzip":
        return gziplib.compress(body), [*headers, ("Content-Encoding", "gzip")]
    if encoding == "br":
        return brotli.compress(body), [*headers, ("Content-Encoding", "br")]
    if encoding == "chunked":
        half = len(body) // 2
        parts = [p for p in (body[:half], body[half:]) if p]
        chunked = b"".join(b"%x\r\n%s\r\n" % (len(p), p) for p in parts) + b"0\r\n\r\n"
        return chunked, [*headers, ("Transfer-Encoding", "chunked")]
    return body, list(headers)


def write_warc(path, entries, *, gzip=True) -> None:
    """Each entry: url, date, and optionally status, headers, body, method, type, refers, encoding, id."""
    with open(path, "wb") as out:
        writer = WARCWriter(out, gzip=gzip)
        for e in entries:
            status = e.get("status", 200)
            body, headers = _encoded(e.get("body", b""), e.get("encoding"),
                                     e.get("headers", [("Content-Type", "text/html")]))
            http = StatusAndHeaders(f"{status} {REASONS.get(status, 'Status')}", headers,
                                    protocol="HTTP/1.1")
            record_id = e.get("id") or f"urn:uuid:{uuid.uuid4()}"
            extra = {"WARC-Record-ID": f"<{record_id}>", "WARC-Date": e["date"]}
            if e.get("type", "response") == "revisit":
                refers_url, refers_date = e["refers"]
                record = writer.create_revisit_record(
                    e["url"], e.get("digest", "sha1:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"),
                    refers_url, refers_date, http_headers=http, warc_headers_dict=extra)
            else:
                record = writer.create_warc_record(
                    e["url"], "response", payload=io.BytesIO(body), http_headers=http,
                    warc_headers_dict=extra)
            writer.write_record(record)
            method = e.get("method", "GET")
            if method != "GET":
                request = StatusAndHeaders(f"{method} / HTTP/1.1", [("Host", "e.com")],
                                           is_http_request=True)
                writer.write_record(writer.create_warc_record(
                    e["url"], "request", http_headers=request,
                    warc_headers_dict={"WARC-Date": e["date"],
                                       "WARC-Concurrent-To": f"<{record_id}>"}))


def write_wacz_around(path, warc_paths, pages) -> None:
    """A WACZ as another tool makes it: WARC files and a page list, no sitepdf/ folder."""
    with zipfile.ZipFile(path, "w") as z:
        for warc in warc_paths:
            z.write(warc, f"archive/{warc.name}", compress_type=zipfile.ZIP_STORED)
        lines = [{"format": "json-pages-1.0", "id": "pages", "title": "All Pages"}, *pages]
        z.writestr("pages/pages.jsonl",
                   "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))
