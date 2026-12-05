"""One small archive with every kind of row, for the export and import tests.

Four pages and five page versions:
  /docs/a      current, two versions; the newer has full headers and three pinned files
  /docs/b      current, one version stored the way archives were before format 2
  /docs/gone   deleted, one version
  /docs/ünï    current, one version with a non-ASCII title
"""
from pathlib import Path

from sitepdf.archive import OutlineRow, RecordedFile, SiteRow, open_archive

SITE = "https://e.com/docs/"
A, B, GONE, UNI = (SITE + name for name in ("a", "b", "gone", "ünï"))
CSS, LOGO = SITE + "s.css", SITE + "logo.png"
LOGO2 = "https://cdn.e.com/logo2.png"       # the same bytes as LOGO, at another URL
MISSING = SITE + "missing.js"               # a file that failed: no body
LOOSE = SITE + "loose.json"                 # a file with a body, pinned to no page
PNG = b"\x89PNG fixture bytes"
OLD, NEW = "2026-11-01T10:00:00+00:00", "2026-11-08T10:00:00+00:00"


def html(title: str, text: str) -> bytes:
    return (f"<html><head><title>{title}</title></head><body><main><h1>{title}</h1>"
            f"<p>{text}</p></main></body></html>").encode("utf-8")


def make_archive(path: Path) -> None:
    with open_archive(path) as archive:
        archive.save_site(SiteRow(start_url=A, host="e.com", scope_prefix="/docs/",
                                  includes=[], excludes=["/changelog"], profile="generic",
                                  hide_css=".banner { display: none }"))
        first = archive.start_run("sync", {"tool": "sitepdf 0.1.0"})
        pages = {url: archive.ensure_page(url) for url in (A, B, GONE, UNI)}

        archive.save_capture(pages[A].id, first, html=html("A", "one"), content_hash="a1",
                             final_url=A, title="A", files=[], content_type="text/html",
                             request_url=A, status_code=200,
                             headers=[["Content-Type", "text/html"]],
                             request_headers=[["accept", "text/html"]])
        archive.save_capture(pages[GONE].id, first, html=html("Gone", "bye"),
                             content_hash="g1", final_url=GONE, title="Gone", files=[],
                             content_type="text/html", request_url=GONE, status_code=200,
                             headers=[["Content-Type", "text/html"]],
                             request_headers=[["accept", "text/html"]])
        archive.save_outline(first, [OutlineRow(1, "A", A, True),
                                     OutlineRow(1, "Gone", GONE, False)])
        archive.finish_run(first, "done", {"visited": 2})

        second = archive.start_run("sync", {"tool": "sitepdf 0.1.0"})
        css = RecordedFile(CSS, 200, {"content-type": "text/css"}, b"h1 { color: red }")
        logo = RecordedFile(LOGO, 200, {"content-type": "image/png"}, PNG,
                            raw_headers=[["Content-Type", "image/png"],
                                         ["Content-Encoding", "gzip"],
                                         ["Link", "<a>"], ["Link", "<b>"]],
                            request_headers=[["accept", "image/*"]])
        archive.save_capture(pages[A].id, second, html=html("A", "two"), content_hash="a2",
                             final_url=A + "#top", title="A", content_type="text/html",
                             files=[css, logo, RecordedFile(MISSING, 0, {}, None)],
                             request_url=A, status_code=200,
                             headers=[["Content-Type", "text/html; charset=utf-8"],
                                      ["Content-Encoding", "br"], ["ETag", '"a2"']],
                             request_headers=[["accept", "text/html"],
                                              ["if-none-match", '"a1"']])
        css_version = archive.newest_asset_version(CSS)
        logo2 = RecordedFile(LOGO2, 200, {"content-type": "image/png"}, PNG,
                             raw_headers=[["Content-Type", "image/png"]],
                             request_headers=[["accept", "image/*"]])
        b_version = archive.save_capture(
            pages[B].id, second, html=html("B", "bee"), content_hash="b1",
            final_url=B + "#intro", title="B", content_type="text/html",
            files=[RecordedFile(CSS, 200, css_version.headers, None,
                                reused_version_id=css_version.id), logo2])
        archive.save_capture(pages[UNI].id, second, html=html("Ünï côdé", "ça va"),
                             content_hash="u1", final_url=UNI, title="Ünï côdé", files=[],
                             content_type="text/html; charset=utf-8", request_url=UNI,
                             status_code=200,
                             headers=[["Content-Type", "text/html; charset=utf-8"]],
                             request_headers=[["accept", "text/html"]])
        archive.save_files([RecordedFile(LOOSE, 200, {"content-type": "application/json"},
                                         b'{"loose": true}',
                                         raw_headers=[["Content-Type", "application/json"]],
                                         request_headers=[["accept", "*/*"]])])
        archive.save_outline(second, [OutlineRow(1, "A", A, True), OutlineRow(1, "B", B, True),
                                      OutlineRow(1, "Other pages", None, False),
                                      OutlineRow(2, "Ünï côdé", UNI, False)])
        archive.finish_run(second, "done", {"visited": 3})

        archive.update_page(pages[GONE].id, status="deleted", deleted_at=NEW,
                            redirected_to=A)
        archive.save_redirect("http://e.com/docs/a", A, 301, [["Location", A]])
        archive.save_alias("https://e.com/docs/old", A, "http")
        archive.save_alias("https://e.com/docs/en/a", A, "canonical")
        archive.save_alias("https://e.com/docs/stub", B, "script")
        render = archive.start_run("render")
        archive.finish_run(render, "done", {"rendered": 3, "as_of": None})

        with archive.db as db:
            # fixed dates, so tests can name them; the older version of A first
            db.execute("UPDATE page_version SET captured_at=?", (NEW,))
            db.execute("UPDATE page_version SET captured_at=? WHERE run_id=?", (OLD, first))
            db.execute("UPDATE asset_version SET fetched_at=?, checked_at=?",
                       ("2026-11-08T10:00:05+00:00",) * 2)
            db.execute("UPDATE redirect SET first_seen=?, seen_at=?", (OLD, NEW))
            # page B's version as an archive of format 1 stored it
            db.execute("UPDATE page_version SET request_url=NULL, status_code=NULL,"
                       " headers_json=NULL, request_headers_json=NULL, record_id=NULL"
                       " WHERE id=?", (b_version,))
