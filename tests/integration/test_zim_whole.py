"""Print a zimit ZIM whole, and convert it to a WACZ, at the site's real addresses."""
from pathlib import Path

import pymupdf
import pytest

from site_pdf import main
from tests.integration.test_archive_end_to_end import QUIET
from tests.integration.test_export import records
from tests.integration.test_import_print import RED, summary, text_of
from tests.zim_fixture import PNG, crawl_page, crawl_zim

pytestmark = pytest.mark.integration

# the wrapper warc2zim puts around every inline script
WRAPPED = ('<script>var _____WB$wombat$assign$function_____ = function(name) {return '
           '(self._wb_wombat && self._wb_wombat.local_init && self._wb_wombat.local_init(name))'
           ' || self[name]; };\n'
           'if (!self.__WB_pmw) { self.__WB_pmw = function(obj) { this.__WB_source = obj; '
           'return this; } }\n{\n'
           'let window = _____WB$wombat$assign$function_____("window");\n'
           'let document = _____WB$wombat$assign$function_____("document");\n'
           'document.getElementById("made").textContent = "Made by the wrapped script";\n'
           '}</script>')
MODULE = ('import { window, globalThis, self, document, location, top, parent, frames, opener }'
          ' from "../_zim_static/__wb_module_decl.js";\n'
          'document.body.insertAdjacentHTML("beforeend", "<h2>Made by the module</h2>");\n')


def build(path: Path, module: bool = False) -> Path:
    more = '<a href="app">app</a>' if module else ""
    entries = [
        crawl_page("e.com/", "Home",
                   '<link rel="stylesheet" href="site.css"><h1>Home</h1>'
                   '<p><a href="guide">guide</a> <a href="ref">ref</a></p>'
                   '<img src="../cdn.e.org/logo.png" width="40" height="40">'
                   '<iframe src="../btn.e.org/w.html"></iframe>'
                   f'<p id="made"></p>{WRAPPED}{more}'),
        crawl_page("e.com/guide", "Guide",
                   '<link rel="stylesheet" href="site.css"><h1>Guide</h1>'
                   '<p><a href="./">home</a> <a href="ref">ref</a></p>'),
        crawl_page("e.com/ref", "Reference",
                   '<link rel="stylesheet" href="site.css"><h1>Reference</h1>'),
        ("e.com/site.css", "", "text/css",
         '@import "../fonts.e.org/f.css%3Fv=1"; h1 { color: red }'),
        ("fonts.e.org/f.css?v=1", "", "text/css", "p { font-style: italic }"),
        ("cdn.e.org/logo.png", "", "image/png", PNG),
        crawl_page("btn.e.org/w.html", "Button", "<button>star</button>"),
    ]
    if module:
        entries += [crawl_page("e.com/app", "App",
                               '<h1>App</h1><script type="module" src="app.js"></script>'),
                    ("e.com/app.js", "", "text/javascript", MODULE)]
    return crawl_zim(path, entries, main="e.com/")


def test_a_zimit_zim_prints_with_real_addresses(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    build(tmp_path / "site.zim")
    assert main(["site.zim", *QUIET]) == 0
    pages, toc, links = summary(tmp_path / "site.pdf")
    assert [title for _, title, _ in toc] == ["Home", "Guide", "Reference"]
    assert len(links) >= 4
    with pymupdf.open(str(tmp_path / "site.pdf")) as doc:
        assert any(page.get_images() for page in doc)
        spans = [s for b in doc[0].get_text("dict")["blocks"] for l in b.get("lines", [])
                 for s in l["spans"] if s["text"].strip() == "Home"]
        assert spans and spans[0]["color"] == RED      # the restored style sheet applied
    assert "Made by the wrapped script" in text_of(tmp_path / "site.pdf")


def test_nothing_is_missing_at_print_time(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    build(tmp_path / "site.zim")
    assert main(["site.zim", "--verbose"]) == 0
    assert "0 files not in the archive" in capsys.readouterr().out


def test_the_zim_exports_to_a_valid_wacz_at_real_addresses(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    build(tmp_path / "site.zim")
    assert main(["export", "site.zim"]) == 0
    wacz_main = pytest.importorskip("wacz.main").main
    assert wacz_main(["validate", "-f", str(tmp_path / "site.wacz")]) == 0
    urls = {r["url"] for r in records(tmp_path / "site.wacz")}
    assert {"https://e.com/", "https://e.com/guide", "https://fonts.e.org/f.css?v=1",
            "https://cdn.e.org/logo.png"} <= urls
    assert not any("_zim_static" in u or "zim.invalid" in u for u in urls if u)


def test_a_module_script_runs_without_the_helper_it_imported(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    build(tmp_path / "site.zim", module=True)
    assert main(["site.zim", "--verbose"]) == 0
    assert "0 files not in the archive" in capsys.readouterr().out
    assert "Made by the module" in text_of(tmp_path / "site.pdf")
