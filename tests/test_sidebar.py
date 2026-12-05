from sitepdf.sidebar import NavNode, count_links, prune_to_scope, sidebar_urls

TREE = [
    NavNode("Intro", "https://example.com/docs/intro"),
    NavNode("Guides", None, [
        NavNode("Setup", "https://example.com/docs/setup"),
        NavNode("GitHub", "https://github.com/org/repo"),
    ]),
    NavNode("External", None, [NavNode("Blog", "https://example.com/blog")]),
]


def test_sidebar_urls_depth_first():
    assert sidebar_urls(TREE) == ["https://example.com/docs/intro",
                                  "https://example.com/docs/setup",
                                  "https://github.com/org/repo",
                                  "https://example.com/blog"]


def test_prune_to_scope_drops_out_of_scope_links_and_empty_headers():
    pruned = prune_to_scope(TREE, lambda u: u.startswith("https://example.com/docs"))
    assert pruned == [
        NavNode("Intro", "https://example.com/docs/intro"),
        NavNode("Guides", None, [NavNode("Setup", "https://example.com/docs/setup")]),
    ]
    assert count_links(pruned) == 2


def test_prune_keeps_header_text_when_its_own_link_is_out_of_scope():
    tree = [NavNode("API", "https://other.com/api", [
        NavNode("Auth", "https://example.com/docs/auth")])]
    assert prune_to_scope(tree, lambda u: "example.com" in u) == [
        NavNode("API", None, [NavNode("Auth", "https://example.com/docs/auth")])]
