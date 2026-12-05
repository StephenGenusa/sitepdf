from pathlib import Path

from sitepdf.manifest import PageEntry
from sitepdf.split import UNDATED, part_path, published_year, split_entries


def test_published_year_reads_the_articles_own_date():
    json_ld = ('<html><head><script type="application/ld+json">{"@type": "BlogPosting", '
               '"datePublished": "2025-07-26T09:11:44.579Z"}</script></head>'
               '<body><time datetime="2026-09-01T11:26:25">Sep 1</time></body></html>')
    assert published_year(json_ld) == "2025"   # not the date of a comment below it
    meta = '<html><head><meta property="article:published_time" content="2024-01-02"></head></html>'
    assert published_year(meta) == "2024"
    assert published_year(meta.encode()) == "2024"
    assert published_year("<html><body><p>no date</p></body></html>") is None
    assert published_year('<script type="application/ld+json">{"datePublished": "soon"}</script>') is None


def entry(index, title, level, url):
    return PageEntry(index=index, title=title, level=level, url=url, status="rendered",
                     pdf_name=f"{index}.pdf" if url else None)


def test_split_entries_makes_one_part_per_label_and_keeps_each_parts_headings():
    entries = [entry(0, "Blog", 1, None), entry(1, "a", 2, "u/a"), entry(2, "b", 2, "u/b"),
               entry(3, "c", 2, "u/c"), entry(4, "Notes", 1, None), entry(5, "d", 2, "u/d"),
               entry(6, "e", 2, "u/e")]
    years = {"u/a": "2026", "u/b": "2025", "u/c": "2026", "u/d": "2025", "u/e": None}
    parts = split_entries(entries, lambda e: years[e.url])
    assert list(parts) == ["2026", "2025", UNDATED]   # in the order first met
    assert [e.title for e in parts["2026"]] == ["Blog", "a", "c"]
    assert [e.title for e in parts["2025"]] == ["Blog", "b", "Notes", "d"]
    assert [e.title for e in parts[UNDATED]] == ["Notes", "e"]


def test_split_entries_leaves_out_pages_that_were_not_printed():
    failed = PageEntry(index=1, title="x", level=2, url="u/x", status="failed")
    parts = split_entries([entry(0, "Blog", 1, None), failed], lambda e: "2026")
    assert parts == {}


def test_part_path_adds_the_label_before_the_extension():
    assert part_path(Path("out/blog.pdf"), "2026") == Path("out/blog-2026.pdf")


def test_period_names_the_year_or_the_half_year():
    from sitepdf.split import period

    def page(date):
        return f'<script type="application/ld+json">{{"datePublished": "{date}"}}</script>'

    assert period(page("2026-06-30T23:59:59Z"), "half-year") == "2026-01-to-2026-06"
    assert period(page("2026-07-01T00:00:00Z"), "half-year") == "2026-07-to-2026-12"
    assert period(page("2026-01-01"), "half-year") == "2026-01-to-2026-06"
    assert period(page("2025-12-31"), "half-year") == "2025-07-to-2025-12"
    assert period(page("2026-07-01"), "year") == "2026"
    assert period(page("2026-13-01"), "half-year") is None   # not a month
    assert period("<p>no date</p>", "half-year") is None
