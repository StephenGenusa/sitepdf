from sitepdf.urls import (normalize_url, Scope,
                          bare_host, default_scope_prefix, normalize_scope_prefix,
                          try_normalize)


def test_normalize_strips_fragment_and_trailing_slash():
    assert normalize_url("https://quarto.example/notes/llm/intro.html#setup") == \
        "https://quarto.example/notes/llm/intro.html"
    assert normalize_url("https://quarto.example/notes/") == "https://quarto.example/notes"
    assert normalize_url("HTTPS://QUARTO.example/Notes") == "https://quarto.example/Notes"


def test_normalize_keeps_root():
    assert normalize_url("https://quarto.example/") == "https://quarto.example"


def test_normalize_resolves_relative_against_base():
    assert normalize_url("../blog/post.html", base="https://quarto.example/notes/index.html") == \
        "https://quarto.example/blog/post.html"
    assert normalize_url("./k8s/intro.html", base="https://quarto.example/notes/") == \
        "https://quarto.example/notes/k8s/intro.html"


def test_try_normalize_returns_none_for_malformed_url():
    assert try_normalize("http://[bad/x") is None
    assert try_normalize("/a/", base="https://quarto.example/x") == "https://quarto.example/a"


def test_bare_host():
    assert bare_host("WWW.Example.com") == "example.com"
    assert bare_host("example.com:8080") == "example.com"
    assert bare_host("docs.example.com") == "docs.example.com"


def test_default_scope_prefix():
    assert default_scope_prefix("https://vllm-sr.ai/docs/intro") == "/docs/"
    # trailing slash means the URL is itself a folder
    assert default_scope_prefix("https://quarto.example/notes/") == "/notes/"
    assert default_scope_prefix("https://example.com") == "/"
    assert default_scope_prefix("https://example.com/index.html") == "/"
    assert default_scope_prefix("https://example.com/docs/intro?x=1#top") == "/docs/"


def test_normalize_scope_prefix():
    assert normalize_scope_prefix("docs") == "/docs/"
    assert normalize_scope_prefix("/docs") == "/docs/"
    assert normalize_scope_prefix("/docs/") == "/docs/"
    assert normalize_scope_prefix("/") == "/"
    assert normalize_scope_prefix("") == "/"


def test_scope_host_and_prefix():
    scope = Scope("vllm-sr.ai", "/docs/")
    assert scope.allows("https://vllm-sr.ai/docs/intro")
    assert scope.allows("https://vllm-sr.ai/docs")  # normalized folder URL
    assert scope.allows("http://www.vllm-sr.ai/docs/faq")
    assert not scope.allows("https://vllm-sr.ai/blog/post")
    assert not scope.allows("https://vllm-sr.ai/docsearch")
    assert not scope.allows("https://github.com/docs/x")
    assert not scope.allows("mailto:someone@vllm-sr.ai")
    assert not scope.allows("https://vllm-sr.ai/docs/img/logo.png")
    # raw Markdown copies of pages, e.g. GitBook's "available as Markdown" link
    assert not scope.allows("https://vllm-sr.ai/docs/intro.md")


def test_scope_root_prefix_allows_whole_host():
    scope = Scope("quarto.example")
    assert scope.allows("https://quarto.example")
    assert scope.allows("https://quarto.example/blog/posts/a.html")


def test_scope_include_and_exclude():
    scope = Scope("vllm-sr.ai", "/docs/",
                  includes=(r"/tutorials/", r"/installation/"),
                  excludes=(r"/docs/next/",))
    assert scope.allows("https://vllm-sr.ai/docs/tutorials/a")
    assert scope.allows("https://vllm-sr.ai/docs/installation/b")
    assert not scope.allows("https://vllm-sr.ai/docs/faq")
    assert not scope.allows("https://vllm-sr.ai/docs/next/tutorials/a")


def test_index_pages_share_the_folder_key():
    key = normalize_url("https://e.com/docs/x")
    assert normalize_url("https://e.com/docs/x/index.html") == key
    assert normalize_url("https://e.com/docs/x/") == key
    assert normalize_url("https://e.com/docs/x/INDEX.HTM") == key
    assert normalize_url("https://e.com/index.html") == normalize_url("https://e.com/")
    assert normalize_url("https://e.com/docs/xindex.html") != key


def test_query_is_sorted_and_tracking_parameters_dropped():
    assert normalize_url("https://e.com/a?b=2&a=1") == normalize_url("https://e.com/a?a=1&b=2")
    assert normalize_url("https://e.com/a?utm_source=x&page=2") == "https://e.com/a?page=2"
    assert normalize_url("https://e.com/a?UTM_Medium=x&fbclid=1&gclid=2&ref=3") == \
        "https://e.com/a"
    assert "?" not in normalize_url("https://e.com/a/?utm_source=x")


def test_a_user_name_before_the_host_is_not_the_host():
    from sitepdf.urls import Scope, bare_host
    assert bare_host("e.com:x@evil.example") == "evil.example"
    assert bare_host("user@www.e.com:8080") == "e.com"
    assert not Scope("e.com").allows("https://e.com:x@evil.example/docs/")
    assert not Scope("e.com").allows("https://e.com@evil.example/docs/")


def test_an_address_a_browser_would_read_differently_is_out_of_scope():
    from sitepdf.urls import Scope
    scope = Scope("e.com")
    assert scope.allows("https://e.com/docs/")
    assert not scope.allows("https://evil.example\\@e.com/docs/")   # a browser reads \ as /
    assert not scope.allows("https://user:secret@e.com/docs/")
    assert not scope.allows("https://user@e.com/docs/")


def test_looks_like_a_file_and_scope_pages_override():
    from sitepdf.urls import Scope, looks_like_a_file
    assert looks_like_a_file("/docs/build.md")
    assert looks_like_a_file("/wiki/Node.js")
    assert looks_like_a_file("/img/LOGO.PNG")
    assert not looks_like_a_file("/docs/intro")

    md = "https://github.com/org/repo/blob/main/docs/build.md"
    other_md = "https://github.com/org/repo/blob/main/docs/other.md"
    scope = Scope("github.com", "/org/repo/", pages=frozenset((md,)))
    assert scope.allows(md)
    assert not scope.allows(other_md)
    assert not scope.allows("https://evil.example\\@github.com/org/repo/blob/main/docs/build.md")
