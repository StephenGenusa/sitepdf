# sitepdf

**Turn a documentation site, wiki or blog into one bookmarked PDF, and keep a versioned local archive of it.**

![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue)
![Playwright](https://img.shields.io/badge/browser-Playwright%20Chromium-45ba4b)
![Storage](https://img.shields.io/badge/archive-SQLite-003b57)

## TL;DR

```bash
git clone https://github.com/StephenGenusa/sitepdf.git
cd sitepdf
uv sync
uv run playwright install chromium
uv run python site_pdf.py https://docs.astral.sh/uv/
```

The result is a single PDF with the site's sidebar as bookmarks and working internal links. Everything downloaded is kept in `archives/`, so you can print again later without touching the network.

**Refreshing is the same command.** Run it again next week or next year:

```bash
uv run python site_pdf.py https://docs.astral.sh/uv/
```

Unchanged pages are checked quickly and not downloaded again, new and changed pages are added, and only those are printed again; the rest of the PDF comes from cached pages. Older versions of each page stay in the archive, so the local copy is a history of the site, not just its latest state.

```mermaid
flowchart LR
    W([Website]) -->|sync| A[(SQLite archive<br/>archives/NAME.sqlite)]
    A -->|render, offline| C[Per-page PDFs<br/>work/NAME/]
    C -->|assemble| P([NAME.pdf<br/>bookmarks + links])
```

## Table of contents

- [Features](#features)
- [Installation](#installation)
- [Quickstart](#quickstart)
- [How it works](#how-it-works)
- [Usage guide](#usage-guide)
  - [Commands](#commands)
  - [Choosing what to capture](#choosing-what-to-capture)
  - [Updating an archive](#updating-an-archive)
  - [Printing options](#printing-options)
  - [History: as-of, since and deleted pages](#history-as-of-since-and-deleted-pages)
  - [Page lists](#page-lists)
  - [Building a list from links](#building-a-list-from-links)
  - [Collections](#collections)
  - [Exporting to WACZ](#exporting-to-wacz)
  - [Printing a WACZ or WARC file](#printing-a-wacz-or-warc-file)
  - [A topic PDF from a Wikipedia ZIM file](#a-topic-pdf-from-a-wikipedia-zim-file)
  - [Printing or converting a ZIM file](#printing-or-converting-a-zim-file)
  - [Large sites](#large-sites)
  - [Polite crawling](#polite-crawling)
- [Option reference](#option-reference)
- [Files and exit codes](#files-and-exit-codes)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## Features

- **One PDF per site**, with nested bookmarks taken from the sidebar and links between pages rewritten to jump inside the PDF.
- **Archive first, print second.** Pages and their files go into SQLite. Printing is fully offline.
- **Incremental.** Later runs store a new version only when a page's content changed.
- **History.** Print the site as it was on a date, or only what changed since one.
- **Site-aware profiles** for Docusaurus, GitBook, MediaWiki, Mintlify, MkDocs (and Zensical), Quarto, Sphinx and Writerside, plus a generic fallback.
- **Clean pages.** Cookie notices are dismissed, long code lines wrap, and lazy images are loaded.
- **Beyond one site:** ordered URL lists, list building from link pages, and multi-source collections.
- **WARC and WACZ in and out.** Export an archive as a WACZ file that web archive tools replay, and print WACZ and WARC files that other tools made.

## Installation

### Requirements

| Requirement | Notes |
|---|---|
| Python 3.14+ | `uv` installs it for you from `.python-version` |
| [uv](https://docs.astral.sh/uv/) | Recommended. Plain `pip` also works |
| Chromium | Installed through Playwright |
| Git | To clone the repository |

### With uv (recommended)

```bash
git clone https://github.com/StephenGenusa/sitepdf.git
cd sitepdf
uv sync
uv run playwright install chromium
```

On a fresh Linux machine, Chromium may also need system libraries:

```bash
uv run playwright install --with-deps chromium
```

### With pip

The project is run from its checkout rather than installed as a package:

```bash
git clone https://github.com/StephenGenusa/sitepdf.git
cd sitepdf
python3.14 -m venv .venv
source .venv/bin/activate
pip install "playwright>=1.64" "pymupdf>=2.0" "beautifulsoup4>=4.15" "lxml>=6.1.3" "requests>=2.34.2" \
    "warcio>=1.8" "cdxj-indexer>=1.5" "brotli>=1.2" "libzim>=4.1"
playwright install chromium
python site_pdf.py --help
```

> The examples below use `python site_pdf.py`. With uv, write `uv run python site_pdf.py`, or activate `.venv` first.

## Quickstart

**1. Try a few pages first.**

```bash
python site_pdf.py https://docs.astral.sh/uv/ --limit 10
```

**2. Capture and print the whole site.**

```bash
python site_pdf.py https://docs.astral.sh/uv/
```

This writes:

| Path | Contents |
|---|---|
| `docs.astral.sh-uv.pdf` | The finished PDF |
| `archives/docs.astral.sh-uv.sqlite` | Pages, versions and files |
| `work/docs.astral.sh-uv/` | Cached per-page PDFs |

**3. Update it later.** Run the same command again. Unchanged pages are checked quickly, and cached page PDFs are reused.

**4. Reprint without network access**, for example with a smaller scale:

```bash
python site_pdf.py render https://docs.astral.sh/uv/ --zoom 0.85
```

Run commands from the project directory: `archives/`, `work/` and the output PDF are relative to where you are.

## How it works

### Pipeline

```mermaid
flowchart TD
    subgraph sync["sync (online)"]
        S1[Load start page] --> S2[Detect profile and scope]
        S2 --> S3[Collect URLs:<br/>sidebar, sitemap, links]
        S3 --> S4[Visit each page in Chromium]
        S4 --> S5{Changed?}
        S5 -->|yes| S6[Store new version + files]
        S5 -->|no| S7[Record that it was checked]
    end
    S6 --> DB[(Archive)]
    S7 --> DB
    subgraph render["render (offline)"]
        R1[Select versions<br/>newest, as-of or since] --> R2[Replay each page<br/>from the archive]
        R2 --> R3[Dismiss consent, apply CSS]
        R3 --> R4[Print page PDF, with cache]
        R4 --> R5[Merge, bookmark, rewrite links]
    end
    DB --> R1
    R5 --> OUT([PDF])
```

### Offline replay

While printing, the browser asks for files as usual, and every request is answered from the archive. DNS is disabled in the print browser as a backstop.

```mermaid
sequenceDiagram
    participant R as render
    participant B as Chromium
    participant A as Archive
    participant I as Internet
    R->>B: open archived page URL
    loop every request
        B->>A: intercepted request
        alt file is stored
            A-->>B: stored response
        else not stored
            A-->>B: 404
        end
    end
    Note over B,I: no traffic reaches the site
    B-->>R: page PDF
```

### Page lifecycle

```mermaid
stateDiagram-v2
    [*] --> current: found and loaded
    current --> unlisted: still loads, no longer linked
    unlisted --> current: linked again
    current --> deleted: gone or redirected
    unlisted --> deleted: gone or redirected
    deleted --> current: comes back
```

If more than half of the previously current pages look deleted, none are marked deleted unless you pass `--allow-mass-delete`.

### What the archive holds

```mermaid
erDiagram
    page ||--o{ page_version : "has"
    page_version }o--|| blob : "HTML"
    page_version ||--o{ page_version_asset : "uses"
    asset ||--o{ asset_version : "has"
    page_version_asset }o--|| asset_version : "pins"
    asset_version }o--o| blob : "body"
    run ||--o{ page_version : "captured"
    run ||--o{ outline_entry : "bookmarks"
```

Identical content is stored once (blobs are keyed by SHA-256). Each page version remembers the exact file versions it was captured with, so an old version still prints as it looked.

## Usage guide

### Commands

| Command | What it does | Network |
|---|---|---|
| `python site_pdf.py URL` | Sync, then render | yes |
| `python site_pdf.py sync URL` | Download into the archive only | yes |
| `python site_pdf.py render URL` | Print from the archive only | **no** |
| `python site_pdf.py purge URL` | Delete archived pages the site's rules now exclude | no |
| `python site_pdf.py export URL` | Write the archive as a `.wacz` file for other tools | no |
| `python site_pdf.py import FILE` | Read a `.wacz`, `.warc`, `.warc.gz` or `.zim` into a new archive | no |
| `python site_pdf.py collect FILE.toml` | Join several sources into one PDF | yes |
| `python site_pdf.py make-list FILE.toml` | Build a `.txt` page list from links | yes |
| `python site_pdf.py topic "PHRASE" --zim FILE.zim` | Print the articles on a topic from a Wikipedia ZIM file | **no** |

Wherever a `URL` is accepted, a `.txt` [page list](#page-lists) works too. A `.wacz`, `.warc`, `.warc.gz` or `.zim` file is accepted in place of a URL for the default command, `render` and `export`: see [Printing a WACZ or WARC file](#printing-a-wacz-or-warc-file) and [Printing or converting a ZIM file](#printing-or-converting-a-zim-file).

```mermaid
flowchart TD
    Q{What do you want in the PDF?}
    Q -->|One site or docs folder| U[Give the start URL]
    Q -->|Specific pages in my order| L[Write a .txt list]
    Q -->|Everything a few index pages link to| M[make-list recipe]
    Q -->|Several sites as chapters| C[collect file]
    M --> L
```

### Choosing what to capture

The **scope** is a path prefix. By default it is the folder of the start page, or the start URL itself when pages live under it.

```bash
# widen or narrow the area
python site_pdf.py https://example.com/docs/intro --scope /docs/

# keep only, or skip, URLs by regular expression (both repeatable)
python site_pdf.py https://example.com/docs/ --include '/guide/' --exclude '/changelog'
```

The scope is saved in the archive, along with `--include`, `--exclude`, `--profile` and `--hide-css`, so later runs reuse them. An archive covers one scope. Use `--archive` to capture a different part of the same site separately.

After tightening the rules, remove what no longer belongs:

```bash
python site_pdf.py purge https://example.com/docs/ --dry-run   # list
python site_pdf.py purge https://example.com/docs/             # delete
```

The profile is detected from the page. Override it with `--profile`.

### Updating an archive

| Goal | Option |
|---|---|
| Normal update | *(none)* |
| Load every page in full again | `--force` |
| Only fetch pages not stored yet (resume a list) | `--missing` |
| Only visit matching URLs | `--only REGEX` |
| Only the first N pages of a list (new blog posts) | `--first N` |
| Reload specific archived pages, e.g. to get a skipped file | `sync URL --reload REGEX` |

### Printing options

```bash
python site_pdf.py render URL --zoom 0.8 --margin 12mm --output manual.pdf
python site_pdf.py render URL --hide-css '.banner, .feedback { display: none !important; }'
python site_pdf.py render URL --consent hide
```

- `--consent reject` (default) presses *reject*, else *OK*, else *accept*. Also: `accept`, `hide` (no clicks) and `off`.
- `--max-image-width PIXELS` (default 2000; 0 turns scaling off) shrinks wide images as JPEG when printing so image-heavy pages still print; the archive keeps originals.
- `--workers N` sets how many pages print at once (default 4).
- Page PDFs are cached. Changing zoom, margin, CSS, consent mode or image width prints them again, and `--force` always does.
- `--verbose` lists files missing from the archive and links to site pages that are not in the PDF.

### History: as-of, since and deleted pages

```bash
# the site as it was on a date  ->  NAME-asof-2026-11-01.pdf
python site_pdf.py render URL --as-of 2026-11-01

# only pages added or changed since a date  ->  NAME-since-2026-11-01.pdf
python site_pdf.py render URL --since 2026-11-01

# only what changed since the previous PDF
python site_pdf.py URL --since last

# also print removed pages, in a "Deleted pages" section
python site_pdf.py render URL --include-deleted
```

In a `--since` PDF, bookmarks are marked `[new]` or `[updated]`. Dates are `YYYY-MM-DD` or ISO 8601 times (UTC unless a zone is given). `--as-of` and `--since` cannot be combined.

```mermaid
timeline
    title One archive, several views
    First sync : Pages A, B, C stored
    Later sync : B changes : D is added
    Latest sync : C is removed
    render : newest A, B, D
    render --since (later sync) : B updated, D new
    render --as-of (first sync) : A, B, C as they were
```

### Page lists

A `.txt` file prints exactly the pages you list, in your order. No links are followed.

```text
# comments start with #
## Getting started
https://example.com/intro
https://example.com/install   Installing (optional custom title)

## Reference
https://example.com/api
```

```bash
python site_pdf.py reading.txt      # -> reading.pdf, archives/reading.sqlite
```

`## Name` lines become bookmark groups. All URLs in one list must be on the same host.

### Building a list from links

`make-list` reads index pages and writes a list you can edit before capturing.

```toml
output = "lists/my-topics.txt"

[[source]]
page = "https://en.wikipedia.org/wiki/Outline_of_computer_science"
take = "body"          # terms | items | body | all
group = "sections"     # "sections" groups by heading; any other text names one group

[[source]]
page = "https://example.com/blog?p={n}"
pages = [0, 20]                    # numbered index pages
take = "all"
group = "Blog"
include_page = false
match = "/blog/[^/?]+/[^/?]+$"     # keep only matching links
```

| `take` | Links picked |
|---|---|
| `body` | Links in the article text |
| `items` | First link of each list entry |
| `terms` | First link of each defined term |
| `all` | Everything except reference lists |

An optional `[pool]` section adds pages linked from at least `min_pages` of a set of overview pages. See [`lists/wikipedia-cs.toml`](lists/wikipedia-cs.toml).

```bash
python site_pdf.py make-list lists/my-topics.toml
python site_pdf.py make-list lists/my-topics.toml --new   # prepend only new links, stopping at the first unchanged source page
python site_pdf.py lists/my-topics.txt
```

### Collections

A collection captures several sources, each with its own archive, and merges them into one PDF with bookmarks grouped by section.

```toml
title = "My Python shelf"
output = "python-shelf.pdf"

[[section]]
title = "Advanced"

  [[section.source]]
  title = "Packaging Guide"
  url = "https://packaging.python.org/en/latest/"
  scope = "/en/latest/"
  # also: include = [...], exclude = [...], hide_css = "..."
```

```bash
python site_pdf.py collect shelf.toml
python site_pdf.py collect shelf.toml --render-only      # no syncing
python site_pdf.py collect shelf.toml --delay 5          # options apply to every source
```

A section can also generate its sources from links on a page with `[section.sources_from]`. Working examples are in [`collections/`](collections/).

### Exporting to WACZ

`export` writes an archive as a [WACZ](https://specs.webrecorder.net/wacz/latest/) file, the zipped form of the WARC web archive format. Replay tools such as ReplayWeb.page and pywb open it, and `warc2zim` can turn it into a ZIM file.

```bash
python site_pdf.py export https://docs.astral.sh/uv/              # -> docs.astral.sh-uv.wacz
python site_pdf.py export https://docs.astral.sh/uv/ --latest     # newest versions only
python site_pdf.py export lists/reading.txt --output shelf.wacz
```

By default the whole history is exported: every stored version of every page and file, including pages marked deleted. `--latest` keeps only the newest version of each current page, with the files it was captured with.

| In the file | Contents |
|---|---|
| `archive/data-NNNNN.warc.gz` | One WARC record per page version, file version and redirect. A new file starts at about 1 GB |
| `indexes/index.cdx` | Index of the records |
| `pages/pages.jsonl` | The pages, with titles and dates |
| `sitepdf/` | This tool's own data: page status, outline, site settings and which files each page version used. Other tools ignore it |

What to know about an export:

- Bodies are stored decoded, so records are faithful in meaning, not in wire bytes. `Content-Length` is rewritten, and `Content-Encoding` and `Transfer-Encoding` are left out.
- Cookies, authorization headers and the text of `--user-agent` are not in the file, because they were never stored.
- Pages and files archived before format 2 are exported with what was stored then: no request record, and for a page only its content type.
- A body used at several addresses is written once. Later uses are `revisit` records that point at it.
- There is no signing, full-text index or screenshot.

### Printing a WACZ or WARC file

A web archive file made by another tool, such as Browsertrix, ArchiveWeb.page or `wget --warc-file`, prints the same way a site does. The file is first imported into an archive of its own, then printed from it with no network access.

```bash
python site_pdf.py talks.wacz                         # import once, then print -> talks.pdf
python site_pdf.py import talks.warc.gz               # import only -> archives/talks.sqlite
python site_pdf.py render talks.wacz --as-of 2026-11-03
```

The archive is named after the file and is a second copy of its content on disk. Naming the file again prints from that archive without importing again.

Which responses become pages depends on the file:

| File | Pages | Order |
|---|---|---|
| A WACZ this tool exported | Exactly the pages, versions, outline and settings that were exported | As exported |
| Another tool's WACZ | The pages its page list names | The page list's order |
| A bare `.warc` or `.warc.gz` | Every HTML response on the host of the first one | The order in the file |
| Any, with `--pages FILE.txt` | The pages the [page list](#page-lists) names | The list's order and `##` groups |

`--scope`, `--include` and `--exclude` narrow the pages further, and `--profile` names the site's generator when it is not detected.

The bookmarks come from the `--pages` list when one is given. Otherwise they follow the sidebar of the first page when the site's generator is recognized, with the remaining pages under "Other pages". When there is no sidebar, the pages are listed flat in their order.

A file that holds several captures of a page gives the page several versions, so `--as-of` and `--since` work on it. A page is printed with the stylesheets and images captured nearest to it in time.

What to know about an import:

- Only responses to `GET` requests over http or https are used. Content a page fetched by `POST` is missing from the print.
- A file larger than `--max-asset-size` is not stored.
- A WACZ this tool exported is restored without loss, and can be synced again afterwards. Restore only exports you trust: a later `sync` requests the addresses the file holds, though only on the site's own host.
- `purge` does not apply to an archive imported from another tool's file, and `sync` does not take a file.
- The import ends with a line for anything it left out: files that were too large, listed pages the file does not hold, and skipped responses.

### A topic PDF from a Wikipedia ZIM file

A [ZIM file](https://wiki.openzim.org/wiki/ZIM_file_format) from the Kiwix library holds a whole wiki offline. `topic` picks the articles on one subject out of it and prints them, with no network access and no crawl delay.

```bash
python site_pdf.py topic "amateur radio" --zim wikipedia_en_all_maxi_2026-08.zim
```

This writes three things, each named after the phrase:

| File | What it is |
|---|---|
| `lists/amateur-radio.txt` | The chosen articles as a [page list](#page-lists), in print order |
| `archives/amateur-radio.sqlite` | Those articles and the images and stylesheets they use |
| `amateur-radio.pdf` | The PDF, one bookmark per article |

The phrase comes first, before any option. Set `SITEPDF_ZIM` to the ZIM's path to leave `--zim` out. A phrase that starts with a dash goes after `--`: `topic -- "-80 dBm" --zim FILE`.

| Option | Meaning | Default |
|---|---|---|
| `--zim FILE` | The ZIM file | `$SITEPDF_ZIM` |
| `--max N` | The most articles to include, counting the starting article | 500 |
| `--start NAME` | The starting article, by title | the best title match for the phrase |
| `--category-depth N` | Levels of subcategory to read: 0, 1 or 2 | 1 |
| `--list-only` | Write the list and stop | off |
| `--replace-list` | Replace a list that differs from the new selection | off |
| `--pages LIST.txt` | Print this list; no phrase is given | none |

The printing options (`--zoom`, `--margin`, `--output`, `--volume-size`, `--split`, `--workers`, `--verbose`) work as usual. `--scope`, `--include`, `--exclude` and `--profile` are refused, because the list says which pages are wanted.

**How articles are chosen.** The command finds a starting article for the phrase and prints its name first. An article is then included when at least two of these hold:

- the starting article links to it;
- it is in one of the starting article's categories, or in a subcategory within `--category-depth` levels;
- it is among the first 1,000 results of the ZIM's own search for the phrase.

Articles are ranked by how strongly these agree and the list is cut at `--max`. `--max` is a ceiling: a narrow topic gives fewer articles and the output says so. Category pages are never followed more than two levels down, and no more than 300 are read, so a broad category cannot pull in the whole wiki. Disambiguation pages are left out.

**Editing the list.** Delete, add or reorder lines in the list file, then print it:

```bash
python site_pdf.py topic --pages lists/amateur-radio.txt --zim wikipedia_en_all_maxi_2026-08.zim
```

Running the phrase form again will not overwrite a list you have edited unless you pass `--replace-list`. A changed list rebuilds the archive. An unchanged one only prints.

What to know:

- Links to articles that are not in the PDF point at the live site.
- An address in the list that the ZIM does not hold is reported and skipped.
- `topic` rebuilds only an archive it made. If the archive name is already used by another archive, it stops; pass `--archive` to name a different one.
- A disambiguation page is never chosen as the starting article unless `--start` names it.
- When more articles qualify than `--max` keeps, the count is printed as "about N": the articles past the limit are counted without being read.
- Articles with equal scores are listed in title order.
- A listed entry that is not a page, such as a PDF, is reported and left out.
- Files the pages need that could not be stored are reported in one line, with how many were missing from the ZIM and how many were larger than `--max-asset-size`. A later run that reuses the archive repeats the line.
- Changing `--max-asset-size` rebuilds the archive. An archive built before this was recorded is rebuilt once.
- The list is named after the phrase in any script, for example `lists/日本語.txt`.
- The output counts any image or stylesheet the ZIM does not hold, or that is larger than `--max-asset-size`.
- The archive can be written as a WACZ with `python site_pdf.py export lists/amateur-radio.txt`.
- Only ZIM files made by `mwoffliner`, the scraper behind the Kiwix wiki files, have been tested.

**Checking against a real file.** On `wikipedia_en_all_maxi_2026-08.zim`, on 2026-12-05:

| Phrase | Qualify | Kept | Result |
|---|---|---|---|
| `amateur radio` | about 632 | 500 | list built in 4 seconds (not printed) |

### Printing or converting a ZIM file

A whole ZIM file can be printed, or converted to a WACZ file, without the network.

```bash
python site_pdf.py site.zim                      # import it and print site.pdf
python site_pdf.py export site.zim               # import it and write site.wacz
python site_pdf.py site.zim --pages LIST.txt     # only the pages in a list
```

The import happens once, into `archives/NAME.sqlite`. Later runs reuse it. If the ZIM file changes afterwards, the run stops and says so; delete the archive or pass `--archive` to build another.

**Two kinds of ZIM.** The file's `Scraper` metadata decides how it is read.

| Kind | Made by | Pages | Addresses |
|---|---|---|---|
| Crawl | zimit (warc2zim 2) | the start page's site, in the order pages are first linked, then unlinked ones | the original address each page records; other entries are `scheme://host/path` from their path |
| Wiki | mwoffliner, and any other scraper | the articles: the start page, then by title | the site in the page's canonical link, checked against the ZIM's `Source` |

A scraper other than zimit or mwoffliner is read as a wiki, with a line saying it is untested.

For a crawl, the helper scripts zimit adds are removed and the references in pages and style sheets are turned back into the original addresses, so the archive and any WACZ made from it hold the site as it was on the web.

**Size guard.** A ZIM with more than `--max-pages` pages (default 2,000) is not imported. For a wiki ZIM the message names three ways on: `topic` for a subject from a large ZIM, `--pages LIST.txt` for chosen pages, or a larger `--max-pages`. For a crawl ZIM it names a larger `--max-pages`, and `--pages` only as a way to print fewer pages. With `--pages`, a wiki ZIM gives only those pages and the files they need. A crawl ZIM with `--pages` still copies every file in the ZIM, so `--pages` does not make a very large crawl small. An archive remembers the `--pages` list it was imported with: a later run with a different list, or with none, stops and says so.

**The WACZ says where it came from.** Its `datapackage.json` and each WARC's `warcinfo` record carry `source: converted from ZIM NAME (SCRAPER, DATE)`. This also holds for an archive built by `topic`.

**Known limits.**

- A page that is a JavaScript application may not print. zimit rewrites scripts for its own viewer, and only the common cases are undone.
- An address a script builds at run time is fetched as written, so a file stored under a different address is reported as not in the archive.
- A query string zimit stored in another order or encoding than the page asks for is not matched.
- A file made by zimit 1 (the older layout) is refused with a message.
- A crawl ZIM with no start page is refused with a message.
- Files the crawl never captured, such as advertising and analytics scripts, are reported as not in the archive.

**Checking against real files.** Two samples from the Kiwix library, on 2026-12-05:

| File | Pages | Result |
|---|---|---|
| `gobyexample.com_en_all_2026-10.zim` | 87 | 87 printed, 110 PDF pages, nothing missing, 35 seconds; WACZ 0.3 MB, valid |
| `lesscss.org_en_all_2025-09.zim` | 7 | 6 printed, 200 PDF pages, 36 seconds; `less-preview`, a JavaScript application, failed; WACZ 1.3 MB, valid |

"valid" means `wacz validate` accepted the file.

### Large sites

- `--max-pages` stops a sync after 2000 visited pages by default. Raise it for big sites.
- `--split year` or `--split half-year` writes several PDFs by publication date, read from page metadata. Pages without a date go into an `undated` file.
- `--volume-size MB` writes several PDFs of about that size, in outline order, and `NAME-index.pdf`. Links between them open the other file, so keep them in one folder under their names. Not every PDF viewer follows links to another file.
- `--max-asset-size` (MB, default 125) skips very large files.

```bash
python site_pdf.py make-list lists/hf-community-blog.toml --delay 5   # builds the .txt list
python site_pdf.py lists/hf-community-blog.txt --delay 5 --max-pages 6000
python site_pdf.py render lists/hf-community-blog.txt --split year
```

### Polite crawling

Pages are visited one at a time, with a randomized wait between them (`--delay`, default 3 s; `--check-delay`, default 0.5 s for unchanged pages). When a server asks the sync to slow down (HTTP 429, or 503 with `Retry-After`), it waits and then stays slower. After 20 failures in a row it stops.

Some sites refuse a headless browser, or ask programs to identify themselves:

```bash
python site_pdf.py lists/wikipedia-cs.txt --user-agent 'MyBot/1.0 (you@example.org)'
python site_pdf.py URL --plain-headers
```

Wikipedia's limits for automated clients are in Wikimedia's [Robot policy](https://wikitech.wikimedia.org/wiki/Robot_policy). Respect each site's terms of use, robots policy and content licence: the tool does not check them for you.

## Option reference

Run `python site_pdf.py --help` for the full text.

| Option | Default | Purpose |
|---|---|---|
| `--scope PATH` | from start URL | Path prefix to capture |
| `--include REGEX` / `--exclude REGEX` | none | Filter URLs (repeatable) |
| `--profile NAME` | detected | Site profile |
| `--max-pages N` | 2000 | Visit limit |
| `--limit N` | none | Stop early, for testing |
| `--force` | off | Reload or reprint everything |
| `--only REGEX`, `--first N`, `--missing`, `--reload REGEX` | none | Partial syncs |
| `--delay S` / `--check-delay S` / `--jitter F` | 3.0 / 0.5 / 0.5 | Pacing |
| `--max-failures-in-a-row N` | 20 | Stop on repeated failure (0 = never) |
| `--user-agent TEXT`, `--plain-headers` | off | Request identity |
| `--max-asset-size MB` | 125 | Largest stored file |
| `--asset-max-age DAYS` | 7 | Reuse recently confirmed files |
| `--allow-mass-delete` | off | Accept deletion of over half the site |
| `--output FILE` | `NAME.pdf` | PDF path (or `NAME.wacz` for `export`) |
| `--latest` | off | `export`: newest versions only |
| `--pages FILE` | none | `import`: a `.txt` page list naming the pages, their order and groups |
| `--archive FILE` | `archives/NAME.sqlite` | Archive path |
| `--work-dir DIR` | `work/NAME` | Page PDF cache |
| `--zoom F` | 1.0 | Print scale, 0.1 to 2.0 |
| `--margin LEN` | `0.5in` | Page margin |
| `--hide-css CSS` | none | Extra print CSS |
| `--consent MODE` | `reject` | Cookie notice handling |
| `--max-image-width PIXELS` | `2000` | Downscale wide images when printing (`0` = off) |
| `--workers N` | 4 | Parallel printing |
| `--split MODE` | none | `year` or `half-year` |
| `--volume-size MB` | none | Linked volumes plus an index |
| `--as-of DATE` / `--since DATE\|last` | none | Historical output |
| `--include-deleted` | off | Add deleted pages |
| `--dry-run` | off | Preview a purge |
| `--verbose` | off | List missing files and links |
| `--version` | | Print the version and exit |

## Files and exit codes

```text
.
├── site_pdf.py          # command line entry point
├── sitepdf/             # the library
│   └── profiles/        # one module per site generator
├── collections/         # example collection files
├── lists/               # example page lists and make-list recipes
├── tests/               # unit and integration tests
├── archives/            # created at run time (git-ignored)
└── work/                # created at run time (git-ignored)
```

`NAME` is the host, plus the docs folder when there is one (`docs.astral.sh-uv`), or the list file's name.

Archives are in format 2. An archive made by an older copy of the tool is upgraded in place the first time it is opened, and older copies then refuse it. From format 2 on, each stored page and file keeps its status, its headers as the server sent them, the request headers and a record ID. Cookies, authorization headers and the text of `--user-agent` are never stored.

| Exit code | Meaning |
|---|---|
| `0` | Success |
| `1` | Finished, but some pages (or collection sources) failed |
| `2` | Could not run or did not print: bad input, locked archive, scope mismatch, or the sync stopped |

## Troubleshooting

| Symptom | Try |
|---|---|
| Only a few pages captured | Check the printed scope, then pass `--scope /docs/` |
| `warning: stopped at --max-pages` | Raise `--max-pages` |
| `This archive captures scope ...` | Use `--archive` with a new file |
| Pages refused (429 or 403) | Increase `--delay`, add `--user-agent` or `--plain-headers`, run again later |
| Headers, banners or sidebars printed | Add `--hide-css` |
| Missing images or files | `render ... --verbose`, then `sync ... --reload REGEX` |
| Code or tables too wide | Lower `--zoom` |
| `Executable doesn't exist` | `playwright install chromium` |
| `FILE has changed since it was imported` | Delete the named archive to import the file again, or pass `--archive` with a new name. `render FILE` still prints the earlier import |
| `ARCHIVE already exists` on `import` | The file was imported before. Print it with `render FILE`, or delete the archive first |
| An imported page lacks content | It was fetched by `POST`, or was over `--max-asset-size`; the import's summary lines say which |

## Development

```mermaid
flowchart LR
    CLI[site_pdf.py] --> SYNC[sync] & PUB[publish] & ASM[assemble]
    CLI --> COL[collection] & LM[listmaker]
    SYNC --> CAP[capture] --> BR[browser]
    SYNC --> ARC[(archive)]
    PUB --> ARC
    PUB --> W[workers] --> REP[replay]
    REP --> ARC
    REP --> CON[consent] & LAY[layout] & IMG[images]
    CAP --> PRO[profiles]
```

```bash
uv sync --extra test
uv run pytest                    # unit tests
uv run pytest -m integration     # needs a browser; uses a local server
```

To support another site generator, add a module in `sitepdf/profiles/` that defines a `Profile` (content selector, CSS to hide, sidebar parser, default excludes) and register it in `sitepdf/profiles/__init__.py`.

## License

MIT. See [LICENSE](LICENSE).
