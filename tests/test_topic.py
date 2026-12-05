import pytest

from sitepdf.topic import (NoStart, category_members, is_article, is_disambiguation,
                           links_of, list_text, select, slug, start_article)
from sitepdf.urllist import read_url_list
from sitepdf.zimread import open_zim
from tests.zim_fixture import radio_entries, write_zim

W = "https://en.wikipedia.org/wiki/"
ROOTS = ["Category:Amateur_radio", "Category:Hobbies"]


@pytest.fixture(scope="module")
def radio(tmp_path_factory):
    entries, redirects = radio_entries()
    return write_zim(tmp_path_factory.mktemp("radio") / "radio.zim", entries,
                     redirects=redirects, main="Amateur_radio")


def test_is_article():
    assert is_article("Morse_code") and not is_article("Category:Radio")
    assert not is_article("Portal:Radio") and not is_article("_mw_/site.css")


def test_disambiguation_is_read_from_wgcategories(radio):
    with open_zim(radio) as zim:
        assert is_disambiguation(zim.text("Radio_(disambiguation)"))
        assert not is_disambiguation(zim.text("Amateur_radio"))


def test_links_are_resolved_deduplicated_and_local(radio):
    with open_zim(radio) as zim:
        found = links_of(zim, zim.text("Amateur_radio"))
        assert found[:3] == ["Morse_code", "Antenna", "Computer"]
        assert found.count("Amateur_radio") == 1          # Ham_radio resolved
        assert "Category:Amateur_radio" in found          # the category block is in the page
        assert not any(x.startswith(("http", "#")) for x in found)


def test_links_can_be_limited_to_one_block(radio):
    with open_zim(radio) as zim:
        assert links_of(zim, zim.text("Amateur_radio"), "#mw-normal-catlinks") \
            == ["Category:Amateur_radio", "Category:Hobbies"]


def test_start_is_the_exact_title_then_a_suggestion(radio):
    with open_zim(radio) as zim:
        assert start_article(zim, "amateur radio") == "Amateur_radio"
        assert start_article(zim, "ham radio") == "Amateur_radio"      # a redirect is followed
        assert start_article(zim, "anything", start="Morse code") == "Morse_code"
        assert start_article(zim, "radio") != "Radio_(disambiguation)"
        with pytest.raises(NoStart):
            start_article(zim, "zzzz qqqq")
        with pytest.raises(NoStart):
            start_article(zim, "x", start="No such article")


def test_category_members_by_level_and_a_cycle_ends(radio):
    with open_zim(radio) as zim:
        level0, pages0, hit0 = category_members(zim, ROOTS, 0)
        assert level0 == {"Amateur_radio": 0, "Morse_code": 0, "DXing": 0, "Stamp_collecting": 0}
        assert (pages0, hit0) == (2, False)
        level1, pages1, _ = category_members(zim, ROOTS, 1)
        assert level1["Contesting"] == 1 and "Deep_page" not in level1 and pages1 == 3
        level2, pages2, _ = category_members(zim, ROOTS, 2)
        assert level2["Deep_page"] == 2 and pages2 == 4      # the cycle is not read twice


def test_category_walk_stops_at_the_page_limit(radio):
    with open_zim(radio) as zim:
        members, pages, hit = category_members(zim, ROOTS, 2, max_pages=2)
        assert pages == 2 and hit is True and "Contesting" not in members


def test_selection_needs_two_signals_and_is_ranked(radio):
    with open_zim(radio) as zim:
        s = select(zim, "amateur radio")
    assert s.start == "Amateur_radio" and s.paths[0] == "Amateur_radio"
    # Morse_code: link 3 + category 3 + search 2 = 8; DXing: 3 + 2 = 5;
    # Antenna: link 3 + search 2 = 5; Contesting: category level 1 (2) + search 2 = 4
    assert s.paths[1] == "Morse_code"
    assert set(s.paths[2:4]) == {"Antenna", "DXing"} and s.paths[4] == "Contesting"
    assert "Computer" not in s.paths           # a link alone
    assert "Stamp_collecting" not in s.paths   # a category alone
    assert "Deep_page" not in s.paths          # search alone at depth 1
    assert "Radio_(disambiguation)" not in s.paths and "Portal:Radio" not in s.paths
    assert s.qualifying == 5 and s.category_pages == 3 and not s.category_limit_hit
    assert s.links == 4 and s.in_categories == 4 and s.search_hits >= 5


def test_depth_and_limit(radio):
    with open_zim(radio) as zim:
        assert "Deep_page" in select(zim, "amateur radio", category_depth=2).paths
        assert "Contesting" not in select(zim, "amateur radio", category_depth=0).paths
        cut = select(zim, "amateur radio", limit=2)
        assert cut.paths == ["Amateur_radio", "Morse_code"]
        # past the limit nothing is read, so the disambiguation page there is counted
        assert cut.qualifying == 6
        assert cut.exact is False


def test_slug():
    assert slug("Amateur Radio") == "amateur-radio"
    assert slug("  C++ / C#  ") == "c-c"
    assert slug("Yagi–Uda antenna") == "yagi-uda-antenna"
    assert slug("Café") == "cafe"
    assert slug("日本語 ラジオ") == "日本語-ラジオ"
    assert slug("a_b/c..d") == "a-b-c-d" and slug("!!!") == ""


def test_list_text_is_a_url_list_with_titles(radio, tmp_path):
    with open_zim(radio) as zim:
        s = select(zim, "amateur radio")
        text = list_text(zim, zim.addresses(s.start), s, "amateur radio")
    path = tmp_path / "l.txt"
    path.write_text(text, encoding="utf-8")
    pairs = read_url_list(path)
    assert pairs[0] == (W + "Amateur_radio", "Amateur radio")
    assert pairs[1] == (W + "Morse_code", "Morse code")
    assert len(pairs) == 5 and text.startswith("# ")


def test_a_disambiguation_page_with_the_exact_title_is_not_the_start(tmp_path):
    from tests.zim_fixture import article
    source = write_zim(tmp_path / "m.zim", [
        article("Mercury", "Mercury", "Mercury may mean the planet or the element.",
                links=["Mercury_(planet)"], hidden=["All disambiguation pages"]),
        article("Mercury_(planet)", "Mercury (planet)", "Mercury is a planet."),
    ])
    with open_zim(source) as zim:
        assert start_article(zim, "mercury") == "Mercury_(planet)"
        assert start_article(zim, "mercury", start="Mercury") == "Mercury"   # when asked for


def test_articles_past_the_limit_are_not_read(radio, monkeypatch):
    with open_zim(radio) as zim:
        whole = select(zim, "amateur radio")
        assert whole.exact is True
        read = []
        real = zim.text
        monkeypatch.setattr(zim, "text", lambda path, *a, **k: (read.append(path),
                                                               real(path, *a, **k))[1])
        cut = select(zim, "amateur radio", limit=2)
        assert not set(read) & (set(whole.paths) - set(cut.paths))


def test_the_search_runs_once_for_a_topic(radio, monkeypatch):
    from sitepdf import zimread
    runs = []
    real = zimread.Searcher
    monkeypatch.setattr(zimread, "Searcher", lambda archive: (runs.append(1), real(archive))[1])
    with open_zim(radio) as zim:
        first = start_article(zim, "machine calculates")     # no such title
        assert first == "Computer"
        select(zim, "machine calculates", start=first)
    assert len(runs) == 1


def test_equal_articles_are_ordered_by_title_and_files_are_not_articles(tmp_path):
    from tests.zim_fixture import article, category
    source = write_zim(tmp_path / "t.zim", [
        article("Start", "Start", "soaring", links=["Zeta_x", "Beta_y", "Chart.pdf"],
                categories=["Kites"]),
        article("Zeta_x", "Alpha thing", "nothing", categories=["Kites"]),
        article("Beta_y", "Zulu thing", "nothing", categories=["Kites"]),
        ("Chart.pdf", "Chart", "application/pdf", b"%PDF-1.4"),
        category("Kites", members=["Start", "Zeta_x", "Beta_y", "Chart.pdf"]),
    ], main="Start")
    with open_zim(source) as zim:
        chosen = select(zim, "soaring", start="Start")
    assert chosen.paths == ["Start", "Zeta_x", "Beta_y"]
