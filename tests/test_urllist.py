from pathlib import Path

import pytest

from sitepdf.urllist import read_url_list


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "pages.txt"
    path.write_text(text, encoding="utf-8")
    return path


def test_reads_urls_in_order_with_optional_titles(tmp_path):
    path = write(tmp_path, """# my reading list
https://unsloth.ai/docs

https://unsloth.ai/docs/get-started/install   Installing Unsloth
  https://unsloth.ai/docs/basics/faq#top\tFAQ and tips
""")
    assert read_url_list(path) == [
        ("https://unsloth.ai/docs", ""),
        ("https://unsloth.ai/docs/get-started/install", "Installing Unsloth"),
        ("https://unsloth.ai/docs/basics/faq", "FAQ and tips"),
    ]


def test_repeated_urls_are_kept_once(tmp_path):
    path = write(tmp_path, "https://e.com/a\nhttps://e.com/a/\nhttps://e.com/b\n")
    assert [u for u, _ in read_url_list(path)] == ["https://e.com/a", "https://e.com/b"]


@pytest.mark.parametrize("text, message", [
    ("# nothing here\n\n", "no URLs"),
    ("https://e.com/a\nnot a url\n", "line 2"),
    ("https://e.com/a\nhttps://other.com/b\n", "one site"),
])
def test_bad_lists_are_refused_with_a_reason(tmp_path, text, message):
    with pytest.raises(ValueError, match=message):
        read_url_list(write(tmp_path, text))


def test_www_and_bare_host_count_as_one_site(tmp_path):
    path = write(tmp_path, "https://www.e.com/a\nhttps://e.com/b\n")
    assert len(read_url_list(path)) == 2


def test_heading_lines_group_the_pages_that_follow(tmp_path):
    from sitepdf.urllist import list_outline
    path = write(tmp_path, """# made by make-list
https://e.com/intro
## Algorithms and data structures
https://e.com/sort   Sorting
https://e.com/tree
## Glossary
https://e.com/sort
https://e.com/adt
""")
    nodes = list_outline(path)
    assert [(n.title, n.url) for n in nodes] == [
        ("", "https://e.com/intro"),
        ("Algorithms and data structures", None),
        ("Glossary", None)]
    assert [(c.title, c.url) for c in nodes[1].children] == [
        ("Sorting", "https://e.com/sort"), ("", "https://e.com/tree")]
    # a page already listed is not listed again
    assert [c.url for c in nodes[2].children] == ["https://e.com/adt"]
    assert [u for u, _ in read_url_list(path)] == [
        "https://e.com/intro", "https://e.com/sort", "https://e.com/tree", "https://e.com/adt"]


def test_a_heading_with_no_new_pages_is_left_out(tmp_path):
    from sitepdf.urllist import list_outline
    path = write(tmp_path, "https://e.com/a\n## Empty\nhttps://e.com/a\n## Next\nhttps://e.com/b\n")
    assert [n.title for n in list_outline(path)] == ["", "Next"]
