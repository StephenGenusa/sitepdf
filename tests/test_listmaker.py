from pathlib import Path

import pytest

from sitepdf.listmaker import Source, load_recipe, pick_links, write_list
from sitepdf.urllist import list_outline

WIKI = "https://en.wikipedia.org/wiki/"
HEAD = '<html><head><meta name="generator" content="MediaWiki 1.45"></head><body><div id="content">'
TAIL = "</div></body></html>"

GLOSSARY = HEAD + f"""<h1 id="firstHeading">Glossary of computer science</h1>
<div class="mw-parser-output">
<div class="hatnote">See also <a href="{WIKI}Glossary_of_mathematics">maths glossary</a></div>
<div class="mw-heading mw-heading2"><h2 id="A">A</h2></div>
<dl>
 <dt><dfn><a href="{WIKI}Abstract_data_type">abstract data type</a> (ADT)</dfn></dt>
 <dd>A model for <a href="{WIKI}Data_type">data types</a>.<sup class="reference"><a href="#cite_note-1">[1]</a></sup></dd>
 <dt><dfn>agent architecture</dfn></dt>
 <dd>Not linked as a term, but see <a href="{WIKI}Intelligent_agent">agents</a>.</dd>
 <dt><dfn><a class="new" href="/w/index.php?title=Nonexistent_term&amp;action=edit&amp;redlink=1">nonexistent term</a></dfn></dt>
</dl>
<div class="mw-heading mw-heading2"><h2 id="B">B</h2></div>
<dl>
 <dt><dfn><a href="/wiki/Binary_search_algorithm">binary search</a></dfn> and <a href="{WIKI}Search">search</a></dt>
 <dd>See <a href="#A">above</a>, <a href="{WIKI}File:Binary_search.svg">the figure</a>,
     <a href="https://www.example.com/x">a book</a> and
     <a href="{WIKI}Glossary_of_computer_science">this glossary</a>.</dd>
</dl>
<div class="mw-heading mw-heading2"><h2 id="See_also">See also</h2></div>
<ul><li><a href="{WIKI}Outline_of_computer_science">Outline</a></li></ul>
<div class="mw-heading mw-heading2"><h2 id="References">References</h2></div>
<div class="reflist"><ol class="references"><li><a href="{WIKI}Addison-Wesley">Addison-Wesley</a></li></ol></div>
<div class="navbox"><a href="{WIKI}Aspect-oriented_programming">AOP</a></div>
</div>""" + TAIL

OUTLINE = HEAD + f"""<h1 id="firstHeading">Outline of computer science</h1>
<div class="mw-parser-output">
<p>Computer science is the study of <a href="{WIKI}Computation">computation</a>.</p>
<h2>Mathematical foundations <span class="mw-editsection">[<a href="/w/index.php?action=edit">edit</a>]</span></h2>
<ul><li><a href="{WIKI}Graph_theory">Graph theory</a></li>
    <li><a href="{WIKI}Abstract_data_type">ADT</a></li></ul>
<h2>Algorithms and data structures</h2>
<ul><li><a href="{WIKI}Merge_sort">Merge sort</a></li></ul>
<h2>External links</h2>
<ul><li><a href="{WIKI}ACM">ACM</a></li></ul>
</div>""" + TAIL

GLOSSARY_URL = WIKI + "Glossary_of_computer_science"
OUTLINE_URL = WIKI + "Outline_of_computer_science"


def urls(picked):
    return [u for _, u in picked]


def test_terms_takes_the_first_link_of_each_defined_term():
    picked = pick_links(GLOSSARY, GLOSSARY_URL, take="terms", group="Glossary")
    assert picked == [("Glossary", WIKI + "Abstract_data_type"),
                      ("Glossary", WIKI + "Binary_search_algorithm")]


def test_body_groups_by_section_and_skips_what_is_not_article_text():
    picked = pick_links(GLOSSARY, GLOSSARY_URL, take="body", group="sections")
    assert picked == [
        ("A", WIKI + "Abstract_data_type"), ("A", WIKI + "Data_type"),
        ("A", WIKI + "Intelligent_agent"),
        ("B", WIKI + "Binary_search_algorithm"), ("B", WIKI + "Search")]
    # skipped: the hatnote, the reference, the red link, the same-page anchor, the
    # File: page, the other site, the glossary itself, See also, References, the navbox


def test_links_before_the_first_heading_go_under_the_page_title():
    picked = pick_links(OUTLINE, OUTLINE_URL, take="body", group="sections")
    assert picked == [
        ("Outline of computer science", WIKI + "Computation"),
        ("Mathematical foundations", WIKI + "Graph_theory"),
        ("Mathematical foundations", WIKI + "Abstract_data_type"),
        ("Algorithms and data structures", WIKI + "Merge_sort")]


def test_all_keeps_navigation_boxes_but_not_references():
    found = urls(pick_links(GLOSSARY, GLOSSARY_URL, take="all", group="Everything"))
    assert WIKI + "Aspect-oriented_programming" in found
    assert WIKI + "Outline_of_computer_science" in found
    assert WIKI + "Addison-Wesley" not in found


def test_write_list_merges_sources_and_reads_back(tmp_path: Path):
    out = tmp_path / "cs.txt"
    picked = (pick_links(OUTLINE, OUTLINE_URL, take="body", group="sections")
              + [("Glossary", GLOSSARY_URL)]
              + pick_links(GLOSSARY, GLOSSARY_URL, take="terms", group="Glossary"))
    count = write_list(out, picked, header=["made by a test"])
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# made by a test\n")
    assert count == 6  # Abstract_data_type appears once, under its first group
    nodes = list_outline(out)
    assert [n.title for n in nodes] == ["Outline of computer science",
                                        "Mathematical foundations",
                                        "Algorithms and data structures", "Glossary"]
    assert [c.url for c in nodes[3].children] == [GLOSSARY_URL, WIKI + "Binary_search_algorithm"]


def write_recipe(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "cs.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_recipe(tmp_path: Path):
    recipe = load_recipe(write_recipe(tmp_path, f"""
output = "cs.txt"
[[source]]
page = "{OUTLINE_URL}"
[[source]]
page = "{GLOSSARY_URL}"
take = "terms"
group = "Glossary"
include_page = false
"""))
    assert recipe.output == Path("cs.txt")
    assert recipe.sources == [
        Source(OUTLINE_URL, take="body", group="sections", include_page=True),
        Source(GLOSSARY_URL, take="terms", group="Glossary", include_page=False)]


def test_recipe_output_defaults_to_the_recipe_name(tmp_path: Path):
    recipe = load_recipe(write_recipe(tmp_path, f'[[source]]\npage = "{OUTLINE_URL}"\n'))
    assert recipe.output == Path("cs.txt")


@pytest.mark.parametrize("text, message", [
    ('output = "x.txt"\n', "no \\[\\[source\\]\\]"),
    ('[[source]]\ntake = "terms"\n', "needs a page"),
    (f'[[source]]\npage = "{OUTLINE_URL}"\ntake = "everything"\n', "take"),
    ('output = "x.pdf"\n[[source]]\npage = "https://e.com/a"\n', "\\.txt"),
    ("not toml = = 1", "not valid TOML"),
])
def test_bad_recipes_are_refused_with_a_reason(tmp_path: Path, text, message):
    with pytest.raises(ValueError, match=message):
        load_recipe(write_recipe(tmp_path, text))


def fake_fetch(pages: dict):
    def fetch(urls):
        for url in urls:
            yield url, url, pages[url]
    return fetch


def test_make_list_reads_each_source_and_writes_the_list(tmp_path: Path, monkeypatch):
    from sitepdf.listmaker import make_list
    monkeypatch.chdir(tmp_path)
    recipe = write_recipe(tmp_path, f"""
[[source]]
page = "{OUTLINE_URL}"
include_page = false
[[source]]
page = "{GLOSSARY_URL}"
take = "terms"
group = "Glossary"
""")
    report = make_list(recipe, fetch=fake_fetch({OUTLINE_URL: OUTLINE, GLOSSARY_URL: GLOSSARY}))
    assert report.output == Path("cs.txt")
    assert report.counts == [(OUTLINE_URL, 4), (GLOSSARY_URL, 3)]
    assert report.written == 6
    nodes = list_outline(tmp_path / "cs.txt")
    assert [n.title for n in nodes] == ["Outline of computer science",
                                        "Mathematical foundations",
                                        "Algorithms and data structures", "Glossary"]
    # the glossary page itself comes first in its group
    assert nodes[3].children[0].url == GLOSSARY_URL
    text = (tmp_path / "cs.txt").read_text(encoding="utf-8")
    assert "# made by make-list from cs.toml" in text


def test_a_source_page_with_sections_is_listed_under_its_own_title(tmp_path: Path, monkeypatch):
    from sitepdf.listmaker import make_list
    monkeypatch.chdir(tmp_path)
    recipe = write_recipe(tmp_path, f'[[source]]\npage = "{OUTLINE_URL}"\n')
    make_list(recipe, fetch=fake_fetch({OUTLINE_URL: OUTLINE}))
    nodes = list_outline(tmp_path / "cs.txt")
    assert nodes[0].title == "Outline of computer science"
    assert nodes[0].children[0].url == OUTLINE_URL


SUBFIELDS = HEAD + f"""<h1 id="firstHeading">Outline of computer science</h1>
<div class="mw-parser-output">
<div class="mw-heading mw-heading2"><h2 id="Subfields">Subfields</h2></div>
<p>Overview of <a href="{WIKI}Computer_science">computer science</a>.</p>
<div class="mw-heading mw-heading3"><h3 id="Mathematical_foundations">Mathematical foundations</h3></div>
<ul><li><a href="{WIKI}Graph_theory">Graph theory</a></li></ul>
<div class="mw-heading mw-heading3"><h3 id="Algorithms">Algorithms and data structures</h3></div>
<ul><li><a href="{WIKI}Merge_sort">Merge sort</a></li></ul>
<div class="mw-heading mw-heading2"><h2 id="History">History</h2></div>
<ul><li><a href="{WIKI}History_of_computing">History of computing</a></li></ul>
</div>""" + TAIL


def test_subheadings_name_the_groups_of_the_links_under_them():
    picked = pick_links(SUBFIELDS, OUTLINE_URL, take="body", group="sections")
    assert picked == [
        ("Subfields", WIKI + "Computer_science"),
        ("Mathematical foundations", WIKI + "Graph_theory"),
        ("Algorithms and data structures", WIKI + "Merge_sort"),
        ("History", WIKI + "History_of_computing")]


def page_with(title: str, *names: str) -> str:
    links = "".join(f'<li><a href="{WIKI}{n}">{n}</a></li>' for n in names)
    return HEAD + f'<h1 id="firstHeading">{title}</h1><div class="mw-parser-output"><ul>{links}</ul></div>' + TAIL


def test_load_recipe_with_a_pool(tmp_path: Path):
    from sitepdf.listmaker import Pool
    recipe = load_recipe(write_recipe(tmp_path, f"""
[[source]]
page = "{OUTLINE_URL}"
[pool]
group = "More topics"
min_pages = 3
pages = ["{WIKI}Computer_science", {{ page = "{WIKI}Template:Computer_science", take = "all" }}]
"""))
    assert recipe.pool == Pool(group="More topics", min_pages=3, pages=[
        Source(WIKI + "Computer_science", take="body", group="More topics", include_page=False),
        Source(WIKI + "Template:Computer_science", take="all", group="More topics",
               include_page=False)])


@pytest.mark.parametrize("pool, message", [
    ('min_pages = 2\n', "needs pages"),
    (f'pages = ["{WIKI}A"]\nmin_pages = 0\n', "min_pages"),
    (f'pages = [{{ take = "all" }}]\n', "needs a page"),
])
def test_bad_pools_are_refused(tmp_path: Path, pool, message):
    text = f'[[source]]\npage = "{OUTLINE_URL}"\n[pool]\n' + pool
    with pytest.raises(ValueError, match=message):
        load_recipe(write_recipe(tmp_path, text))


def test_pool_adds_pages_linked_from_enough_pool_pages(tmp_path: Path, monkeypatch):
    from sitepdf.listmaker import make_list
    monkeypatch.chdir(tmp_path)
    p1, p2, p3 = WIKI + "P1", WIKI + "P2", WIKI + "P3"
    pages = {
        OUTLINE_URL: OUTLINE,                                   # lists Graph_theory, Merge_sort, ...
        p1: page_with("P1", "Data_compression", "Parser", "Human", "Graph_theory"),
        p2: page_with("P2", "Parser", "Data_compression", "Emotion", "Graph_theory"),
        p3: page_with("P3", "Data_compression"),
    }
    asked = []

    def fetch(urls):
        asked.extend(urls)
        for url in urls:
            yield url, url, pages[url]

    recipe = write_recipe(tmp_path, f"""
[[source]]
page = "{OUTLINE_URL}"
include_page = false
[pool]
group = "More topics"
min_pages = 2
pages = ["{p1}", "{p2}", "{p3}", "{OUTLINE_URL}"]
""")
    report = make_list(recipe, fetch=fetch)
    assert asked.count(OUTLINE_URL) == 1  # a source that is also in the pool is read once
    nodes = list_outline(tmp_path / "cs.txt")
    more = next(n for n in nodes if n.title == "More topics")
    # on 2 or more pool pages, and not already listed; Graph_theory keeps its place
    assert [c.url for c in more.children] == [WIKI + "Data_compression", WIKI + "Parser"]
    assert report.pool == 2


BLOG = "https://e.com/blog/"
LISTING = """<html><body><nav><a href="/models">Models</a> <a href="/blog">Blog</a></nav>
<a href="/blog/ann/first-post">First</a> <a href="/ann">ann</a>
<a href="/blog/bob/second-post">Second</a>
<a href="/blog/community?p=1">Next</a></body></html>"""


def test_match_keeps_only_links_whose_address_fits_the_pattern():
    picked = pick_links(LISTING, BLOG + "community?p=0", take="all", group="Blog",
                        match=r"/blog/[^/?]+/[^/?]+$")
    assert picked == [("Blog", BLOG + "ann/first-post"), ("Blog", BLOG + "bob/second-post")]


def test_a_page_range_makes_one_source_per_number(tmp_path: Path):
    recipe = load_recipe(write_recipe(tmp_path, f"""
[[source]]
page = "{BLOG}community?p={{n}}"
pages = [0, 2]
take = "all"
group = "Blog"
include_page = false
match = "/blog/[^/?]+/[^/?]+$"
"""))
    assert recipe.sources == [
        Source(f"{BLOG}community?p={n}", take="all", group="Blog", include_page=False,
               match="/blog/[^/?]+/[^/?]+$") for n in (0, 1, 2)]


@pytest.mark.parametrize("lines, message", [
    ('page = "https://e.com/list?p={n}"', "pages"),
    ('page = "https://e.com/list"\npages = [0, 2]', r"\{n\}"),
    ('page = "https://e.com/list?p={n}"\npages = [3, 1]', "first and last"),
    ('page = "https://e.com/list?p={n}"\npages = "0-2"', "first and last"),
    ('page = "https://e.com/list"\nmatch = "("', "match"),
])
def test_bad_ranges_and_patterns_are_refused(tmp_path: Path, lines, message):
    with pytest.raises(ValueError, match=message):
        load_recipe(write_recipe(tmp_path, "[[source]]\n" + lines + "\n"))


def test_make_list_with_a_range_and_a_pattern(tmp_path: Path, monkeypatch):
    from sitepdf.listmaker import make_list
    monkeypatch.chdir(tmp_path)
    recipe = write_recipe(tmp_path, f"""
[[source]]
page = "{BLOG}community?p={{n}}"
pages = [0, 1]
take = "all"
group = "Blog"
include_page = false
match = "/blog/[^/?]+/[^/?]+$"
""")
    second = LISTING.replace("first-post", "third-post")
    report = make_list(recipe, fetch=fake_fetch({BLOG + "community?p=0": LISTING,
                                                 BLOG + "community?p=1": second}))
    assert report.counts == [(BLOG + "community?p=0", 2), (BLOG + "community?p=1", 2)]
    assert report.written == 3  # second-post is on both pages and is listed once
    text = (tmp_path / "cs.txt").read_text(encoding="utf-8")
    assert f"# source: {BLOG}community?p={{n}} for n from 0 to 1" in text
    assert text.count("# source:") == 1


PEOPLE = HEAD + f"""<h1 id="firstHeading">List of computer scientists</h1>
<div class="mw-parser-output">
<p>See also the <a href="{WIKI}List_of_programmers">list of programmers</a>.</p>
<div class="mw-heading mw-heading2"><h2 id="A">A</h2></div>
<ul>
 <li><a href="{WIKI}Hal_Abelson">Hal Abelson</a> – wrote about <a href="{WIKI}Scheme_(programming_language)">Scheme</a></li>
 <li><a class="new" href="/w/index.php?title=No_Article&amp;redlink=1">No Article</a> – <a href="{WIKI}Logic">logic</a></li>
 <li>Unlinked Person – nothing to take</li>
 <li><a href="/wiki/Frances_Allen">Frances Allen</a> – compilers</li>
</ul>
<div class="mw-heading mw-heading2"><h2 id="See_also">See also</h2></div>
<ul><li><a href="{WIKI}List_of_pioneers_in_computer_science">Pioneers</a></li></ul>
</div>""" + TAIL


def test_items_takes_the_first_link_of_each_list_entry():
    picked = pick_links(PEOPLE, WIKI + "List_of_computer_scientists", take="items",
                        group="Computer scientists")
    # not the topics mentioned after a name, not the intro's link, not See also;
    # an entry whose own link is red gives nothing rather than its second link
    assert picked == [("Computer scientists", WIKI + "Hal_Abelson"),
                      ("Computer scientists", WIKI + "Frances_Allen")]


def test_match_allows_file_like_urls_that_fit_the_pattern():
    html = """<html><body>
    <a href="/org/repo/blob/main/docs/build.md">Build</a>
    <a href="/org/repo/blob/main/docs/logo.png">Logo</a>
    </body></html>"""
    picked = pick_links(html, "https://github.com/org/repo/tree/main/docs",
                        take="all", group="Docs", match=r"/blob/main/docs/.*\.md$")
    assert picked == [("Docs", "https://github.com/org/repo/blob/main/docs/build.md")]


def test_make_list_new_prepends_new_links_and_stops_at_first_unchanged_page(tmp_path: Path,
                                                                            monkeypatch):
    from sitepdf.listmaker import make_list
    monkeypatch.chdir(tmp_path)
    recipe = write_recipe(tmp_path, f"""
[[source]]
page = "{BLOG}community?p={{n}}"
pages = [0, 2]
take = "all"
group = "Blog"
include_page = false
match = "/blog/[^/?]+/[^/?]+$"
""")
    with pytest.raises(ValueError, match="no list yet"):
        make_list(recipe, fetch=fake_fetch({}), new_only=True)

    # initial list has p0 and p1
    p0_old = LISTING
    p1_old = LISTING.replace("first-post", "third-post").replace("second-post", "fourth-post")
    p2_old = LISTING.replace("first-post", "fifth-post").replace("second-post", "sixth-post")
    make_list(recipe, fetch=fake_fetch({
        BLOG + "community?p=0": p0_old,
        BLOG + "community?p=1": p1_old,
        BLOG + "community?p=2": p2_old,
    }))

    # now one new post appears on p0 (keeping bob/second-post), p1 has no new posts, p2 must not be fetched
    p0_new = LISTING.replace("first-post", "brand-new")
    fetched, closed = [], []

    def tracking_fetch(urls):
        class Gen:
            def __init__(self):
                self._it = iter(urls)
            def __iter__(self):
                return self
            def __next__(self):
                u = next(self._it)
                fetched.append(u)
                pages = {BLOG + "community?p=0": p0_new,
                         BLOG + "community?p=1": p1_old,
                         BLOG + "community?p=2": p2_old}
                return u, u, pages[u]
            def close(self):
                closed.append(True)
        return Gen()

    report = make_list(recipe, fetch=tracking_fetch, new_only=True)
    assert report.added == 1
    assert report.written == 7
    assert fetched == [BLOG + "community?p=0", BLOG + "community?p=1"]
    assert closed == [True]
    nodes = list_outline(tmp_path / "cs.txt")
    assert nodes[0].children[0].url == BLOG + "ann/brand-new"
    assert nodes[0].children[1].url == BLOG + "ann/first-post"
    text = (tmp_path / "cs.txt").read_text(encoding="utf-8")
    assert "# 1 new pages added by make-list --new on " in text

    # running --new again when nothing is new leaves the file untouched
    before = text
    fetched.clear()
    report2 = make_list(recipe, fetch=tracking_fetch, new_only=True)
    assert report2.added == 0 and report2.written == 7
    assert fetched == [BLOG + "community?p=0"]
    assert (tmp_path / "cs.txt").read_text(encoding="utf-8") == before
