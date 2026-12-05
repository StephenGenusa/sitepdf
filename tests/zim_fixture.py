"""Build small ZIM files for tests, with pages shaped like the ones mwoffliner writes."""
import json
from pathlib import Path
from urllib.parse import quote

from libzim.writer import Creator, Hint, Item, StringProvider

METADATA = {"Title": "Tiny", "Date": "2026-08-25", "Scraper": "mwoffliner 2.0.0",
            "Source": "en.wikipedia.org", "Language": "eng"}
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360f8cfc0f01f00050001ff89993d1d0000000049454e44ae426082")


class _Entry(Item):
    def __init__(self, path, title, mimetype, body):
        super().__init__()
        self.path, self.title, self.mimetype, self.body = path, title, mimetype, body

    def get_path(self):
        return self.path

    def get_title(self):
        return self.title

    def get_mimetype(self):
        return self.mimetype

    def get_contentprovider(self):
        return StringProvider(self.body)

    def get_hints(self):
        return {Hint.FRONT_ARTICLE: self.mimetype == "text/html"}


def write_zim(path: Path, entries, *, redirects=(), main: str | None = None,
              metadata: dict[str, str] | None = None) -> Path:
    """entries are (path, title, mimetype, body); redirects are (path, title, target)."""
    path = Path(path)
    path.unlink(missing_ok=True)
    with Creator(path).config_indexing(True, "eng") as creator:
        if main:
            creator.set_mainpath(main)
        for entry in entries:
            creator.add_item(_Entry(*entry))
        for source, title, target in redirects:
            creator.add_redirection(source, title, target, {Hint.FRONT_ARTICLE: True})
        for key, value in {**METADATA, **(metadata or {})}.items():
            creator.add_metadata(key, value)
    return path


def _ref(path: str) -> str:
    return quote(path, safe="/()_-.,'!*~")


def article(path: str, title: str, text: str = "", *, links=(), categories=(), hidden=(),
            images=(), styles=("_mw_/site.css",),
            base: str = "https://en.wikipedia.org/wiki/") -> tuple[str, str, str, str]:
    """An article entry: canonical link, wgCategories, links, images and the category block."""
    up = "../" * path.count("/")
    names = json.dumps([*categories, *hidden])
    head = "".join(f'<link rel="stylesheet" href="./{up}{_ref(s)}">' for s in styles)
    anchors = "".join(
        f'<a href="{href if "://" in href or href.startswith("#") else up + _ref(href)}">'
        f'{href}</a> ' for href in links)
    pictures = "".join(f'<img src="./{up}{_ref(i)}">' for i in images)

    def block(names):
        return "".join(f'<li><a href="{up}{_ref("Category:" + n.replace(" ", "_"))}">{n}</a></li>'
                       for n in names)

    html = (f'<!DOCTYPE html><html><head><meta charset="UTF-8"><title>{title}</title>'
            f'<link rel="canonical" href="{base}{_ref(path)}">'
            f'<script>RLCONF = {{"wgPageName":"{path}","wgCategories":{names}}};</script>'
            f'{head}</head><body><h1>{title}</h1><p>{text}</p><p>{anchors}</p>{pictures}'
            f'<div id="catlinks" class="catlinks">'
            f'<div id="mw-normal-catlinks" class="mw-normal-catlinks">Categories: '
            f'<ul>{block(categories)}</ul></div>'
            f'<div id="mw-hidden-catlinks" class="mw-hidden-catlinks">Hidden categories: '
            f'<ul>{block(hidden)}</ul></div></div></body></html>')
    return path, title, "text/html", html


def category(name: str, *, subcategories=(), members=()) -> tuple[str, str, str, str]:
    """A category page entry, with the two blocks mwoffliner writes."""
    def items(paths):
        return "".join(f'<li><a target="_parent" href="{_ref(p)}">{p}</a></li>' for p in paths)

    subs = ["Category:" + s.replace(" ", "_") for s in subcategories]
    html = (f'<!DOCTYPE html><html><head><meta charset="UTF-8"><title>Category:{name}</title>'
            f'</head><body><div class="mw-category-generated">'
            f'<div id="mw-subcategories"><h2>Subcategories</h2><ul>{items(subs)}</ul></div>'
            f'<div id="mw-pages"><h2>Pages in category</h2><ul>{items(members)}</ul></div>'
            f'</div></body></html>')
    return "Category:" + name.replace(" ", "_"), f"Category:{name}", "text/html", html


def radio_entries(broken_images: bool = False):
    """(entries, redirects) of a small wiki about amateur radio, for selection tests.

    With broken_images the start article also names an image that is absent
    and one of 300,000 bytes.
    """
    yes = "This is about amateur radio."
    extra = ["_assets_/x/gone.webp", "_assets_/x/big.png"] if broken_images else []
    entries = [
        article("Amateur_radio", "Amateur radio", yes,
                links=["Morse_code", "Antenna", "Computer", "Ham_radio",
                       "Radio_(disambiguation)", "Portal:Radio", "https://example.com/x",
                       "#top"],
                categories=["Amateur radio", "Hobbies"],
                hidden=["Articles with short description"], images=extra),
        article("Morse_code", "Morse code", yes, categories=["Amateur radio"]),
        article("Antenna", "Antenna", yes),
        article("Computer", "Computer", "A machine that calculates."),
        article("DXing", "DXing", yes, categories=["Amateur radio"]),
        article("Contesting", "Contesting", yes, categories=["Amateur radio contests"]),
        article("Stamp_collecting", "Stamp collecting", "Philately.", categories=["Hobbies"]),
        article("Deep_page", "Deep page", yes, categories=["Deep"]),
        article("Radio_(disambiguation)", "Radio (disambiguation)", yes,
                hidden=["All disambiguation pages", "Disambiguation pages"]),
        article("Portal:Radio", "Portal:Radio", yes),
        category("Amateur radio", subcategories=["Amateur radio contests"],
                 members=["Amateur_radio", "Morse_code", "DXing"]),
        category("Amateur radio contests", subcategories=["Deep", "Amateur radio"],
                 members=["Contesting"]),
        category("Deep", members=["Deep_page"]),
        category("Hobbies", members=["Stamp_collecting", "Amateur_radio"]),
        ("_mw_/site.css", "", "text/css", "h1{color:red}"),
    ]
    if broken_images:
        entries.append(("_assets_/x/big.png", "", "image/png", PNG + b"\0" * 300_000))
    return entries, [("Ham_radio", "Ham radio", "Amateur_radio")]


# --- the layout zimit (warc2zim 2) writes: host/path entries, pages with an inserted block

ZIMIT = "warc2zim 2.3.1,Browsertrix-Crawler 1.14.1,zimit 3.1.3"


def wb_insert(address: str, depth: int) -> str:
    """The block warc2zim puts at the top of every page's head."""
    up = "../" * depth
    scheme, rest = address.split("://", 1)
    host = rest.split("/", 1)[0]
    return (f'<!-- WB Insert -->\n<script src="{up}_zim_static/wombat.js"></script>\n'
            f'<script src="{up}_zim_static/wombatSetup.js"></script>\n<script>\n'
            f'  const current_url = (function () {{ var href = new URL(window.location.href); '
            f'href.hash = ""; return href.toString(); }})();\n'
            f'  const wbinfo = wombatSetup.getWombatInfo(\n    current_url,\n    "{host}",\n'
            f'    "{scheme}",\n    "{address}",\n    current_url\n  );\n'
            f'  if (window && window._WBWombatInit) {{ window._WBWombatInit(wbinfo); }}\n'
            f'</script>\n<!-- End WB Insert -->')


def crawl_page(path: str, title: str, body: str, *, scheme: str = "https",
               insert: bool = True) -> tuple[str, str, str, str]:
    """A page entry at host/path, as zimit stores it."""
    block = wb_insert(f"{scheme}://{path}", path.count("/")) if insert else ""
    return path, title, "text/html", (
        f'<!DOCTYPE html><html><head>{block}<meta charset="UTF-8"><title>{title}</title>'
        f'</head><body>{body}</body></html>')


def crawl_zim(path: Path, entries, *, redirects=(), main: str, helpers: bool = True,
              scraper: str = ZIMIT) -> Path:
    """A ZIM in zimit's layout; mainPage redirects to the start page, as zimit does."""
    static = [("_zim_static/wombat.js", "", "text/javascript", "/* wombat */"),
              ("_zim_static/wombatSetup.js", "", "text/javascript", "/* setup */"),
              ("_zim_static/__wb_module_decl.js", "", "text/javascript", "/* decl */")]
    return write_zim(path, [*entries, *(static if helpers else [])],
                     redirects=[*redirects, ("mainPage", "mainPage", main)], main="mainPage",
                     metadata={"Scraper": scraper, "Title": "Crawl", "Source": ""})


def site_entries(extra_page: bool = False):
    """(entries, redirects) of a small crawled site at e.com, in zimit's layout.

    It has a style sheet that loads an image from another host, an embedded
    page on another host, a JSON answer with a query string, a page nothing
    links to and a redirect.
    """
    more = '<a href="extra">extra</a>' if extra_page else ""
    entries = [
        crawl_page("e.com/", "Home",
                   '<link rel="stylesheet" href="site.css"><h1>Home</h1>'
                   '<a href="b">b</a> <a href="a">a</a> <a href="gone">gone</a>'
                   f'<iframe src="../btn.e.org/w.html"></iframe>{more}'),
        crawl_page("e.com/a", "A", '<h1>A</h1><a href="c">c</a> <a href="b">b</a>'),
        crawl_page("e.com/b", "B", '<h1>B</h1><a href="./">home</a>'),
        crawl_page("e.com/c", "e.com/c", "<h1>C</h1>"),
        crawl_page("e.com/orphan", "Orphan", "<h1>Orphan</h1>"),
        ("e.com/site.css", "", "text/css", "body{background:url(../cdn.e.org/bg.png)}"),
        ("cdn.e.org/bg.png", "", "image/png", PNG),
        crawl_page("btn.e.org/w.html", "Button", "<button>star</button>"),
        ("e.com/api?x=1", "", "application/json", '{"ok": true}'),
    ]
    if extra_page:
        entries.append(crawl_page("e.com/extra", "Extra", "<h1>Extra</h1>"))
    return entries, [("e.com/old", "old", "e.com/a")]
