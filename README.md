<p align="center"><img src="assets/brand/banner.png" alt="crawlwise" width="820"></p>

<p align="center">An async web-crawling framework for Python, with adaptive selectors, LLM-ready Markdown and Claude-powered extraction.</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-ee4c9b?style=flat-square&logo=python&logoColor=white">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-a01f63?style=flat-square">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-ffb0d9?style=flat-square">
</p>

crawlwise fetches pages, finds what you want in them, and gives it back in a form you or a
language model can use. It is built on [httpx](https://www.python-httpx.org/) and
[lxml](https://lxml.de/).

- **Selectors that survive redesigns:** when a site renames its classes, crawlwise finds the
  element again by its shape.
- **Pages as clean Markdown:** menus, cookie banners and scripts removed, ready for an LLM.
- **Structure first:** reads the JSON-LD and OpenGraph data that pages already publish.
- **Polite by default:** honours robots.txt, adapts its speed to each server and backs off on
  `429` and `Retry-After`.
- **HTTP first, browser when needed:** pages that look blocked or rendered by JavaScript are
  fetched again in headless Chromium.

> [!NOTE]
> crawlwise is in **early alpha**. Working today: parsing, the site mapper, request/response
> models, spiders, the scheduler, fetchers, downloader middlewares and item pipelines.
> Not written yet: the crawl engine that ties them together, the CLI and AI extraction.

## Contents

- [Install](#install)
- [Quick tour](#quick-tour)
- [Parsing](#parsing)
- [Mapping a site](#mapping-a-site)
- [Spiders, requests and responses](#spiders-requests-and-responses)
- [Scheduler](#scheduler)
- [Fetchers](#fetchers)
- [Downloader middlewares](#downloader-middlewares)
- [Item pipelines](#item-pipelines)
- [Crawl politely](#crawl-politely)
- [Development](#development)
- [License](#license)

## Install

```bash
pip install "crawlwise @ git+https://github.com/HilthonTT/crawlwise"
```

Optional extras:

| Extra     | Adds                                    | For                                   |
| --------- | --------------------------------------- | ------------------------------------- |
| `browser` | [Playwright](https://playwright.dev/python/) | `BrowserFetcher` and escalation of blocked pages |
| `ai`      | [anthropic](https://pypi.org/project/anthropic/) | Claude-powered extraction (coming) |
| `all`     | both of the above                       |                                       |

```bash
pip install "crawlwise[browser] @ git+https://github.com/HilthonTT/crawlwise"
playwright install chromium
```

## Quick tour

```python
import asyncio
from crawlwise.mapper import map_site
from crawlwise.parsing import Selector, find_types, structured_data, to_markdown

# Every URL of a site, from robots.txt, sitemaps and the start page's links.
urls = asyncio.run(map_site("https://example.com", include=["*/blog/*"], limit=500))

# Save an element's fingerprint once; find it again after the site renames .price.
price = Selector(html, url="https://shop.example").css(".price", auto_save=True).get()
price = Selector(new_html, url="https://shop.example").css(".price", adaptive=True).get()

# Main content as Markdown, with absolute links.
md = to_markdown(html, base_url="https://example.com/post/1")

# JSON-LD and <meta> tags.
data = structured_data(html)
products = find_types(data["json_ld"], "Product")
```

## Parsing

Everything lives in `crawlwise.parsing`.

### Selector

`Selector(html, url=...)` wraps an lxml tree. `.css(query)` and `.xpath(query)` return a
`SelectorList` of `Selector`s. `.get(default=None)` gives the text of the first match and
`.getall()` the text of each, whitespace collapsed. Each `Selector` has `.text`, `.attrib` (a dict
of its attributes) and its own `.css()`/`.xpath()` for nested queries. `.links()` returns every
link on the page as an absolute URL.

**Adaptive selection.** Pass `auto_save=True` to store a fingerprint of the matched element
(tag, attributes, text, position among its parents). Later, pass `adaptive=True`: if the query
no longer matches, crawlwise picks the element on the new page that is most similar to the
fingerprint, if the similarity is at least 0.55. Fingerprints are keyed by domain and by the
query, or by `identifier=` when you give one, and are saved in `.crawlwise_adaptive.json`. Assign your own
`AdaptiveStore(path)` to `Selector.store` to save them elsewhere.

### Markdown

`to_markdown(html, base_url="", only_main=True)` picks the main content (`<main>`, `<article>`,
`[role=main]`, `#content`, `.content`, else `<body>`), removes scripts, styles, forms, navigation,
page headers and footers, and elements whose class or id suggests a cookie banner, sidebar,
newsletter box or advert, and renders headings, lists, tables, links and images as
Markdown. Relative links are resolved against `base_url`. Pass `only_main=False` to keep the
whole page.

### Structured data

`structured_data(html)` returns `{"json_ld": [...], "meta": {...}}`: every JSON-LD object
(`@graph` arrays flattened) and the page's `<meta>` tags, OpenGraph and Twitter cards included.
`find_types(objects, "Product", "Offer")` keeps the objects of the given `@type`s.

## Mapping a site

```python
from crawlwise.mapper import map_site

urls = await map_site(
    "https://example.com",
    include=["*/blog/*"],     # shell-style patterns; keep a URL if any matches
    exclude=["*/tag/*"],      # ...and none of these do
    limit=5000,
)
```

`map_site` reads `robots.txt` for `Sitemap:` lines, follows `/sitemap.xml` and nested sitemap
indexes, adds the links on the start page, and returns up to `limit` sorted URLs of the same site.
It is the fastest way to see what a site has before you crawl it.

## Spiders, requests and responses

A spider says where a crawl starts and how each page becomes items and new requests. It never
downloads anything itself.

```python
from crawlwise.core import Item, Request, Spider


class BlogSpider(Spider):
    name = "blog"
    start_urls = ["https://example.com/blog/"]
    allowed_domains = ["example.com"]
    custom_settings = {"max_depth": 2, "max_pages": 200, "concurrency": 4}
    user_agent = "BlogBot/1.0 (+https://me.example)"
    site_delays = {"example.com": 1.0}  # at least one second between two requests

    async def parse(self, response):
        for link in response.css("article h2 a"):
            yield response.follow(link.attrib["href"], callback=self.parse_post)
        for link in response.css("a.next"):
            yield response.follow(link.attrib["href"])

    def parse_post(self, response):
        yield Item(
            url=response.url,
            title=response.css("h1").get(),
            published=next((t.attrib.get("datetime") for t in response.css("time")), None),
        )
```

Callbacks may be sync or async, and may `yield` or `return` dicts, `Item`s and `Request`s (or
lists of them). Override `start_requests()` for logins, POSTs or computed URLs. The default
`parse` saves each HTML page as Markdown (`url`, `status`, `title`, `markdown`), decodes JSON
responses into `data`, and follows every link.

| Class      | What it is |
| ---------- | ---------- |
| `Request`  | URL, `callback`, `method`, `headers`, `body`, `meta` (data passed between callbacks), `priority`, `depth`, `dont_filter`, and `fetcher` (`"http"` or `"browser"`). `Request.post_json(url, payload)` builds a JSON POST for GraphQL and other APIs. |
| `Response` | `url` (after redirects), `status`, `headers`, `body`, the original `request` and `elapsed`. `.text` decodes the body with the charset from the headers, then `<meta charset>`, then UTF-8. `.header(name)` reads a header whatever its case, and `.mime_type` gives the bare media type (`"application/json"`). Also `.json()`, `.selector`, `.css()`, `.xpath()` and `.follow(href)`. |
| `Item`     | A `dict` that also allows `item.title` access. |

Two requests are duplicates when their method, canonical URL (sorted query, lower-case host, no
fragment) and body are equal. `canonicalize_url()` is exported if you need the same rule.

## Scheduler

`Scheduler(max_depth=3, allowed_domains=None, max_pages=None)` is a priority queue: higher
`priority` first, first-in first-out among equals. `enqueue(request)` returns `False` when the
request is a duplicate, too deep, off-domain or over the page budget. Retries do not count against
`max_pages`, and `dont_filter=True` skips the duplicate check.

## Fetchers

All fetchers implement `BaseFetcher`: `await fetch(request) -> Response` and `await close()`.

- **`HttpFetcher(timeout=30.0, http2=False)`**: a pooled `httpx.AsyncClient`. Fast, no
  JavaScript.
- **`BrowserFetcher(headless=True, wait_selector=None, block_resources=True, idle_timeout_ms=10_000)`**:
  renders pages in headless Chromium through Playwright. Images, media and fonts are skipped by
  default; `wait_selector` waits for an element before the page counts as ready.
- **`FetcherRouter(http=None, browser=None, auto_escalate=True)`**: sends each request to the
  fetcher named in `request.fetcher`. A GET whose HTTP response is a `403`/`503` or a near-empty
  JavaScript shell is fetched again in the browser, and `request.meta["escalated"]` is set. A
  `429` is never escalated: the polite answer is to slow down. The browser starts only when first
  needed; if Playwright is not installed, escalation turns itself off.

## Downloader middlewares

Middlewares wrap each fetch. Subclass `BaseMiddleware` and override any of three hooks:

| Hook | Return |
| ---- | ------ |
| `process_request(request)` | `None` to go on, or a `Response` to skip the fetch |
| `process_response(request, response)` | the `Response`, or a `Request` to schedule instead |
| `process_exception(request, exc)` | `None`, or a `Request` to retry |

Built in:

- **`DefaultHeadersMiddleware(user_agent=None)`**: fills in `User-Agent`, `Accept` and
  `Accept-Language` unless the request set them. With no `user_agent`, it rotates common browser
  identities; APIs usually want an honest one.
- **`RobotsTxtMiddleware(agent="*")`**: downloads each site's `robots.txt` once and answers
  disallowed requests with a synthetic `403` and `meta["robots_blocked"] = True`, without contacting
  the site. `Content-Signal` lines (such as `ai-train=no`) end up in `meta["content_signal"]`.
- **`AutoThrottleMiddleware(start_delay=1.0, min_delay=0.25, max_delay=30.0, site_delays=None)`**:
  spaces requests to the same host, however many workers run, while different hosts go in
  parallel. The delay moves toward the server's latency, doubles on `429`/`503`, never drops below
  the host's `site_delays` entry, and waits out any `Retry-After`.
- **`RetryMiddleware(max_retries=2)`**: retries `408`, `429`, `500`, `502`, `503`, `504`, `522`,
  `524` and network errors, at a slightly lower priority. The attempt count is in
  `meta["retry_times"]`.

## Item pipelines

Each item passes through the pipelines in order. Subclass `Pipeline` and override `open()`,
`process_item(item)` (return the item, or `None` to drop it) and `close()`, which runs even when
the crawl fails.

```python
from crawlwise.pipelines import CleanTextPipeline, DedupePipeline, JsonLinesPipeline, Pipeline


class RequireTitle(Pipeline):
    async def process_item(self, item):
        return item if item.get("title") else None


pipelines = [
    CleanTextPipeline(),               # collapse whitespace in every string field
    RequireTitle(),
    DedupePipeline(keys=["url"]),      # drop repeats; without keys, compares whole items
    JsonLinesPipeline("posts.jsonl"),  # one JSON object per line, flushed as written
]
```

## Crawl politely

Read a site's terms and `robots.txt`, prefer its official API when it has one, keep your request
rate low, and don't collect personal data you have no right to. You are responsible for following
the laws where you live. Keep `RobotsTxtMiddleware` and `AutoThrottleMiddleware` on, and set an
honest `user_agent` with a way to contact you.

## Development

```bash
pip install -e ".[dev]"
pytest -m "not network"   # tests marked "network" need internet access
ruff check src tests
mypy
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE). The brand art, generated by `scripts/brand.py`, uses outlines from
[Fredoka](https://fonts.google.com/specimen/Fredoka) and
[M PLUS Rounded 1c](https://fonts.google.com/specimen/M+PLUS+Rounded+1c) (SIL Open Font License).
