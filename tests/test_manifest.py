from sitepdf.manifest import OTHER_PAGES, PageEntry, build_entries, entry_title
from sitepdf.sidebar import NavNode

START = "https://vllm-sr.ai/docs/intro"

SIDEBAR = [
    NavNode("Introduction", "https://vllm-sr.ai/docs/intro"),
    NavNode("Overview", None, [
        NavNode("Goals", "https://vllm-sr.ai/docs/overview/goals"),
    ]),
    NavNode("Getting Started", "https://vllm-sr.ai/docs/installation", [
        # Docusaurus repeats the category page as its first child
        NavNode("Quickstart", "https://vllm-sr.ai/docs/installation/"),
    ]),
]

PAGES = [
    "https://vllm-sr.ai/docs/intro",
    "https://vllm-sr.ai/docs/tutorials/signal/overview",
    "https://vllm-sr.ai/docs/faq",
    "https://vllm-sr.ai/docs/tutorials/global/overview",
    "https://vllm-sr.ai/docs/overview/goals",
    "https://vllm-sr.ai/docs/api/router",
]


def flat(entries):
    return [(e.title, e.level, e.url, e.in_sidebar) for e in entries]


def test_sidebar_then_other_pages_grouped_relative_to_scope():
    entries = build_entries(START, SIDEBAR, PAGES, "/docs/")
    assert flat(entries) == [
        ("Introduction", 1, "https://vllm-sr.ai/docs/intro", True),
        ("Overview", 1, None, True),
        ("Goals", 2, "https://vllm-sr.ai/docs/overview/goals", True),
        ("Getting Started", 1, "https://vllm-sr.ai/docs/installation", True),
        (OTHER_PAGES, 1, None, False),
        ("Api", 2, None, False),
        ("Router", 3, "https://vllm-sr.ai/docs/api/router", False),
        ("Faq", 2, "https://vllm-sr.ai/docs/faq", False),
        ("Tutorials", 2, None, False),
        ("Overview", 3, "https://vllm-sr.ai/docs/tutorials/global/overview", False),
        ("Overview", 3, "https://vllm-sr.ai/docs/tutorials/signal/overview", False),
    ]  # duplicate Quickstart dropped; it has no children of its own


def test_start_page_not_in_sidebar_comes_first():
    entries = build_entries("https://quarto.example/notes/", [
        NavNode("Docker", "https://quarto.example/notes/docker.html")], [], "/")
    assert flat(entries) == [
        ("Notes", 1, "https://quarto.example/notes", False),
        ("Docker", 1, "https://quarto.example/notes/docker.html", True),
    ]


def test_root_page_title_falls_back_to_host():
    entries = build_entries("https://quarto.example/", [], [], "/")
    assert flat(entries) == [("quarto.example", 1, "https://quarto.example", False)]


def test_no_other_pages_header_when_everything_is_in_sidebar():
    entries = build_entries(START, SIDEBAR, ["https://vllm-sr.ai/docs/overview/goals"],
                            "/docs/")
    assert OTHER_PAGES not in [e.title for e in entries]


def test_indices_sequential_and_pending():
    entries = build_entries(START, SIDEBAR, PAGES, "/docs/")
    assert [e.index for e in entries] == list(range(len(entries)))
    assert all(e.status == "pending" for e in entries)


def test_entry_title():
    sidebar_entry = PageEntry(0, "Nav Text", 1, "https://e.com/a", in_sidebar=True,
                              page_title="Page H1")
    other = PageEntry(1, "Slug Title", 2, "https://e.com/b", page_title="Page H1")
    untitled = PageEntry(2, "Slug Title", 2, "https://e.com/c")
    header = PageEntry(3, "Section", 1, None, page_title="ignored")
    assert entry_title(sidebar_entry) == "Nav Text"
    assert entry_title(other) == "Page H1"
    assert entry_title(untitled) == "Slug Title"
    assert entry_title(header) == "Section"


def test_entry_title_adds_prefix_and_suffix_to_pages_only():
    page = PageEntry(index=0, title="Nav", level=1, url="https://e.com/a",
                     page_title="Page H1", prefix="[new] ", suffix=" (deleted 2026-09-12)")
    assert entry_title(page) == "[new] Page H1 (deleted 2026-09-12)"
    header = PageEntry(index=1, title="Section", level=1, url=None, prefix="[new] ")
    assert entry_title(header) == "Section"


def test_empty_sidebar_title_falls_back_to_the_page_title():
    from sitepdf.manifest import PageEntry, entry_title
    entry = PageEntry(0, "", 1, "https://e.com/a", in_sidebar=True)
    entry.page_title = "Installing"
    assert entry_title(entry) == "Installing"
    entry.title = "Install"
    assert entry_title(entry) == "Install"
