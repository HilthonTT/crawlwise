<p align="center"><img src="assets/brand/banner.png" alt="crawlwise" width="820"></p>

<p align="center">An async web-crawling framework for Python, with adaptive selectors, LLM-ready Markdown and Claude-powered extraction.</p>

<p align="center">
  <a href="#quick-tour">Quick tour</a> ·
  <a href="#status">Status</a> ·
  <a href="#development">Development</a> ·
  <a href="#the-girls">The girls</a> ·
  <a href="LICENSE">License</a>
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-ee4c9b?style=flat-square&logo=python&logoColor=white">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-a01f63?style=flat-square">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-ffb0d9?style=flat-square">
  <img alt="Typed" src="https://img.shields.io/badge/typing-mypy-ee4c9b?style=flat-square">
</p>

<img src="assets/girls/tkimz-renegade-coder-python-lab.jpg" alt="An anime girl holding a Python book" width="200" align="right">

crawlwise fetches pages, finds what you want in them, and hands it back in a form you (or a
language model) can use. It is built on [httpx](https://www.python-httpx.org/) and
[lxml](https://lxml.de/), and is designed around three ideas:

- **Selectors that survive redesigns.** Save a fingerprint of an element once; when the site
  renames its classes, crawlwise finds the element again by its shape.
- **Pages as clean Markdown.** Strip the menus, cookie banners and scripts, and keep the text,
  links, lists and tables, ready to feed to an LLM.
- **Structure first.** Read the JSON-LD and OpenGraph data that pages already publish before
  you write a single selector.

> [!NOTE]
> crawlwise is in **early alpha**. The parsing layer, site mapper and request/response models
> work today; the crawl engine, downloaders, CLI and AI extraction are still being written.
> See [Status](#status). APIs may change before 1.0.

<br clear="right">

## Install

crawlwise is not on PyPI yet. Install it from GitHub:

```bash
pip install "crawlwise @ git+https://github.com/HilthonTT/crawlwise"
```

Optional extras, once those parts land: `crawlwise[ai]` (Claude extraction through the
Anthropic SDK), `crawlwise[browser]` (Playwright for JavaScript-heavy pages) and `crawlwise[all]`.

## Quick tour

### Map a site without crawling it

<img src="assets/girls/marin-kitagawa-automate-the-boring-stuff.jpg" alt="Marin Kitagawa holding Automate the Boring Stuff with Python" width="300" align="right">

`map_site` reads `robots.txt`, every sitemap it points to (nested indexes and `.xml.gz`
included) and the links on the start page, then returns the site's URLs. `www.` and the bare
domain count as the same site.

```python
import asyncio
from crawlwise.mapper import map_site

urls = asyncio.run(map_site(
    "https://example.com",
    include=["*/blog/*"],      # shell-style patterns
    exclude=["*/tag/*"],
    limit=500,
))
```

<br clear="right">

### Selectors that heal themselves

<img src="assets/girls/frieren-python.jpg" alt="Frieren reading a Python book" width="300" align="right">

`Selector` wraps an lxml tree with CSS and XPath queries. Pass `auto_save=True` when a query
works to store the element's fingerprint (tag, text, attributes, DOM path and siblings). Later,
`adaptive=True` falls back to the most similar element when the query finds nothing.

```python
from crawlwise.parsing import Selector

page = Selector(html, url="https://shop.example")
price = page.css(".price", auto_save=True).get()

# Next month the site renames .price to .cost:
price = Selector(new_html, url="https://shop.example").css(".price", adaptive=True).get()

# Every other product card shaped like the first one:
cards = page.css(".card")[0].find_similar()
```

Fingerprints live in `.crawlwise_adaptive.json`, keyed by domain. Assign your own
`AdaptiveStore("path.json")` to `Selector.store` to put them somewhere else.

<br clear="right">

### HTML to LLM-ready Markdown

<img src="assets/girls/hatsune-miku-python-for-beginners.jpg" alt="Hatsune Miku holding Python for Beginners" width="200" align="right">

`to_markdown` picks the main content (`<main>`, `<article>`, `#content`…), drops navigation,
footers, scripts, forms and anything that looks like a cookie banner or newsletter popup, and
renders headings, lists, tables, code blocks, links and images. `base_url` makes every link
absolute.

```python
from crawlwise.parsing import to_markdown

md = to_markdown(html, base_url="https://example.com/post/1")
```

Pass `only_main=False` to keep the whole page.

<br clear="right">

### Read the data pages already publish

<img src="assets/girls/nijika-ijichi-think-python.jpg" alt="Nijika Ijichi holding Think Python" width="300" align="right">

Most pages embed structured data for search engines and link previews. `structured_data`
returns every JSON-LD object (flattening lists and `@graph` wrappers) and every `<meta>` tag.

```python
from crawlwise.parsing import find_types, structured_data

data = structured_data(html)
data["meta"]["og:title"]
products = find_types(data["json_ld"], "Product")
```

<br clear="right">

### Requests and responses

<img src="assets/girls/komi-san-python.jpg" alt="Komi-san holding a Python programming book" width="260" align="right">

The models that flow through a crawl are plain dataclasses. A `Request` has a stable
fingerprint for duplicate filtering, and a `Response` decodes its body the way a browser does
(`Content-Type`, then `<meta charset>`, then UTF-8).

```python
from crawlwise.core.models import Request

req = Request.post_json("https://graphql.anilist.co", {"query": "{ Viewer { id } }"})
req.fingerprint            # same method + URL + body → same fingerprint

# Inside a callback:
# response.css("h1").get()
# response.follow("/next", callback=parse_page)
```

<br clear="right">

## Status

| Area | Module | State |
| --- | --- | --- |
| HTML parsing | `crawlwise.parsing.document` | ✅ Done |
| CSS / XPath selectors, adaptive matching | `crawlwise.parsing.selector` | ✅ Done |
| HTML → Markdown | `crawlwise.parsing.markdown` | ✅ Done |
| JSON-LD and OpenGraph | `crawlwise.parsing.structured` | ✅ Done |
| Site mapper | `crawlwise.mapper` | ✅ Done |
| Request, Response, Item | `crawlwise.core.models` | ✅ Done |
| Engine, scheduler, spiders | `crawlwise.core` | 🚧 Planned |
| HTTP and Playwright downloaders | `crawlwise.downloader` | 🚧 Planned |
| Item pipelines | `crawlwise.pipelines` | 🚧 Planned |
| Claude extraction and agent | `crawlwise.ai` | 🚧 Planned |
| Anime and manga sources | `crawlwise.sources.anime` | 🚧 Planned |
| `crawlwise` command | `crawlwise.cli` | 🚧 Planned |

## Crawl politely

<img src="assets/girls/aoba-suzukaze-python-for-beginners.jpg" alt="Aoba Suzukaze reading Python for Beginners" width="300" align="right">

crawlwise is a tool; what you crawl is up to you. Read a site's terms and `robots.txt`, prefer
its official API when it has one, keep your request rate low, and don't collect personal data
you have no right to. You are responsible for following the laws where you live.

<br clear="right">

## Project layout

| Path | Contents |
| --- | --- |
| `src/crawlwise/parsing/` | HTML parsing, selectors, Markdown and structured data |
| `src/crawlwise/core/` | Request/response models; engine, scheduler and spiders to come |
| `src/crawlwise/downloader/` | HTTP and browser fetchers (planned) |
| `src/crawlwise/ai/` | Claude-powered extraction (planned) |
| `src/crawlwise/sources/` | Ready-made spiders for specific sites (planned) |
| `src/crawlwise/mapper.py` | Site URL discovery from sitemaps, `robots.txt` and links |
| `assets/brand/` | Logo, mark and banner, generated by `scripts/brand.py` |
| `assets/girls/` | The anime girls in this README |
| `tests/` | pytest suite |

## Development

```bash
git clone https://github.com/HilthonTT/crawlwise
cd crawlwise
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

pytest -m "not network"   # tests that need no internet
ruff check src tests
mypy
```

The brand art is drawn from glyph outlines, so the SVGs need no fonts installed. To change it,
edit `scripts/brand.py` and follow the instructions at its top.

## The girls

Every girl in this README holds a Python book, and comes from the wonderful
[Anime Girls Holding Programming Books](https://github.com/cat-milk/Anime-Girls-Holding-Programming-Books)
collection. All characters and artwork belong to their respective creators.

| | | |
| :---: | :---: | :---: |
| <img src="assets/girls/elaina-effective-python.jpg" alt="Elaina with Effective Python" width="220"> | <img src="assets/girls/anna-yanami-python.jpg" alt="Anna Yanami holding a Python book" width="260"> | <img src="assets/girls/chiyo-mihama-renegade-coder-python-lab.jpg" alt="Chiyo Mihama with the Python Numbers & Operators Lab" width="260"> |
| <img src="assets/girls/mai-sakurajima-python-programming.jpg" alt="Mai Sakurajima holding Python Programming" width="260"> | <img src="assets/girls/anya-learning-python.jpg" alt="Anya holding Learning Python" width="260"> | <img src="assets/girls/hoshimi-junna-programming-python.jpg" alt="Hoshimi Junna with Programming Python" width="260"> |

## License

[MIT](LICENSE). The brand art uses outlines from [Fredoka](https://fonts.google.com/specimen/Fredoka)
and [M PLUS Rounded 1c](https://fonts.google.com/specimen/M+PLUS+Rounded+1c), both under the SIL Open Font License.
