from pathlib import Path

from sitepdf.titles import page_title, strip_site_name

FIXTURES = Path(__file__).parent / "fixtures"


def test_strip_site_name():
    assert strip_site_name("Welcome | vLLM Semantic Router") == "Welcome"
    assert strip_site_name("Notes – Example Blog") == "Notes"
    assert strip_site_name("A - B - Site") == "A - B"
    assert strip_site_name("Plain title") == "Plain title"


def test_h1_inside_content_wins_over_other_h1():
    html = """<html><head><title>T | Site</title></head><body>
              <header><h1>Site Logo</h1></header>
              <article><h1> Real  Title </h1></article></body></html>"""
    assert page_title(html, "article") == "Real Title"


def test_falls_back_to_any_h1_then_og_then_title():
    assert page_title("<body><h1>Only H1</h1></body>", "article") == "Only H1"
    og = '<head><meta property="og:title" content="From OG | Site"><title>X</title></head>'
    assert page_title(og) == "From OG"
    assert page_title("<head><title>From Title – Site</title></head>") == "From Title"


def test_nothing_found_returns_none():
    assert page_title("<html><body><p>text</p></body></html>") is None


def test_docusaurus_fixture():
    html = (FIXTURES / "docusaurus_sample.html").read_text(encoding="utf-8")
    assert page_title(html, "article") == "Welcome to vLLM Semantic Router"
