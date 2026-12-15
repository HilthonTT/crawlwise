<p align="center"><img src="assets/brand/banner.png" alt="otakrawl" width="820"></p>

<p align="center">An async web-crawling framework for anime and manga sites, with adaptive selectors, LLM-ready Markdown and Claude-powered extraction.</p>

<p align="center">
  <a href="https://github.com/HilthonTT/otakrawl/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/HilthonTT/otakrawl/ci.yml?branch=main&style=flat-square&label=CI&color=ee4c9b"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-ee4c9b?style=flat-square&logo=python&logoColor=white">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-a01f63?style=flat-square">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-ffb0d9?style=flat-square">
</p>

otakrawl fetches pages, finds what you want in them, and gives it back in a form you or a
language model can use. It knows the anime and manga databases, AniList, MyAnimeList (through
Jikan), Kitsu and MangaDex, and turns any of them, or a fan site, into records of one shape. It is
built on [httpx](https://www.python-httpx.org/) and [lxml](https://lxml.de/).

- **Anime and manga built in:** search, seasons, the airing schedule, new manga chapters and
  public watch lists, merged across sources by MyAnimeList and AniList IDs.

- **Selectors that survive redesigns:** when a site renames its classes, otakrawl finds the
  element again by its shape.
- **Pages as clean Markdown:** menus, cookie banners and scripts removed, ready for an LLM.
- **Structure first:** reads the JSON-LD and OpenGraph data that pages already publish.
- **Polite by default:** honours robots.txt, adapts its speed to each server and backs off on
  `429` and `Retry-After`.
- **HTTP first, browser when needed:** pages that look blocked or rendered by JavaScript are
  fetched again in headless Chromium.

> [!NOTE]
> otakrawl is in **early alpha**: the API may change between releases.

## Contents

- [Install](#install)
- [Quick tour](#quick-tour)
- [Anime and manga](#anime-and-manga)
- [Command line](#command-line)
- [Parsing](#parsing)
- [Mapping a site](#mapping-a-site)
- [Spiders, requests and responses](#spiders-requests-and-responses)
- [Running a crawl](#running-a-crawl)
- [Scheduler](#scheduler)
- [Fetchers](#fetchers)
- [Downloader middlewares](#downloader-middlewares)
- [Item pipelines](#item-pipelines)
- [Crawl politely](#crawl-politely)
- [Development](#development)
- [License](#license)

## Install

```bash
pip install "otakrawl @ git+https://github.com/HilthonTT/otakrawl"
```

Optional extras:

| Extra     | Adds                                             | For                                                       |
| --------- | ------------------------------------------------ | --------------------------------------------------------- |
| `browser` | [Playwright](https://playwright.dev/python/)     | `BrowserFetcher` and escalation of blocked pages          |
| `ai`      | [anthropic](https://pypi.org/project/anthropic/) | Claude-powered extraction (`AIExtractor`, `BrowserAgent`) |
| `http2`   | [h2](https://pypi.org/project/h2/)               | `HttpFetcher(http2=True)`                                 |
| `all`     | all of the above                                 |                                                           |

```bash
pip install "otakrawl[browser] @ git+https://github.com/HilthonTT/otakrawl"
playwright install chromium
```

## Quick tour

```python
import asyncio
from otakrawl.mapper import map_site
from otakrawl.parsing import Selector, find_types, structured_data, to_markdown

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

## Anime and manga

`otakrawl.sources.anime` gives every source the same record: `title`, `title_english`,
`title_native`, `kind` (`anime` or `manga`), `format`, `status`, `episodes`, `chapters`, `year`,
`score` (0-100 everywhere), `genres`, `studios`, `authors`, `cover_url`, `url`, `ids` and more
(see `FIELDS`). `merge_media` joins records about the same title by their IDs, or by title, kind
and year.

```python
import asyncio
from otakrawl.core import Engine
from otakrawl.sources.anime import (
    AiringScheduleSpider, AniListSpider, AniListUserListSpider, MangaDexChapterSpider, lookup,
)

# Search AniList and Jikan (plus MangaDex for manga) at once; one merged record per title.
records = asyncio.run(lookup("frieren"))

# A season, most popular first.
fall = asyncio.run(Engine(AniListSpider(season="fall", year=2023, pages=2)).run())

# Episodes airing in the next 7 days, soonest first.
airing = asyncio.run(Engine(AiringScheduleSpider(days=7)).run())

# The newest English chapters of a manga, from its MangaDex ID or URL.
chapters = asyncio.run(Engine(MangaDexChapterSpider("https://mangadex.org/title/a1c7c817-4e59-43b7-9365-09675a149a6f")).run())

# Someone's public AniList list: status, progress and score, with the full title record.
watching = asyncio.run(Engine(AniListUserListSpider("username", statuses=["current"])).run())
```

| Spider                  | Source              | Gives                                                                       |
| ----------------------- | ------------------- | --------------------------------------------------------------------------- |
| `AniListSpider`         | AniList GraphQL     | search, a season, or the most popular titles                                |
| `JikanSpider`           | Jikan (MyAnimeList) | search or the top titles                                                    |
| `MangaDexSpider`        | MangaDex            | manga search or the most followed                                           |
| `KitsuSpider`           | Kitsu               | search or the most popular; see the note below                              |
| `MediaPageSpider`       | any website         | records from JSON-LD on title pages, or from Claude when there is none      |
| `AiringScheduleSpider`  | AniList             | `{episode, airing_at, media}` per episode in a time window                  |
| `AniListUserListSpider` | AniList             | `{status, score, progress, started, completed, media}` per list entry       |
| `MangaDexChapterSpider` | MangaDex            | `{chapter, volume, title, language, published_at, groups, url}` per chapter |

The API spiders send an honest user agent, use one connection per host and keep under each
API's published rate limit. Adult titles are left out unless you pass `include_adult=True`.

> [!IMPORTANT]
> Kitsu documents its API for public use, but `kitsu.app/robots.txt` disallows `/api/` for
> every crawler. With the default middlewares `KitsuSpider` is therefore blocked, and `lookup`
> does not use it. Running it means an engine with `obey_robots=False`, a choice left to you.

## Command line

```bash
otakrawl anime lookup "dungeon meshi" --kind manga      # JSON Lines, one merged record per title
otakrawl anime season fall 2023 --pages 2
otakrawl anime airing --days 3                          # what airs in the next 3 days
otakrawl anime list USERNAME --status current           # a public AniList list
otakrawl manga chapters https://mangadex.org/title/<id> --lang en --lang fr
otakrawl markdown https://example.com/post/1 -o post.md
otakrawl map https://example.com --include "*/anime/*" --limit 500
```

Output is UTF-8 on every platform, so Japanese titles survive a pipe into `jq`. Exit codes: `0`
results, `1` nothing found or the source failed (the reason is on stderr), `2` bad arguments,
`130` interrupted. `-o FILE` writes the result to a file, and leaves an existing file alone when
the command fails. `-v` logs each request. `--cache DIR` keeps responses in `DIR` for 24 hours
and replays them, which saves the sources' rate limits while you experiment.

## Parsing

Everything lives in `otakrawl.parsing`.

### Selector

`Selector(html, url=...)` wraps an lxml tree. `.css(query)` and `.xpath(query)` return a
`SelectorList` of `Selector`s. `.get(default=None)` gives the text of the first match and
`.getall()` the text of each, whitespace collapsed. Each `Selector` has `.text`, `.attrib` (a dict
of its attributes) and its own `.css()`/`.xpath()` for nested queries. `.links()` returns every
link on the page as an absolute URL.

**Adaptive selection.** Pass `auto_save=True` to store a fingerprint of the matched element
(tag, attributes, text, position among its parents). Later, pass `adaptive=True`: if the query
no longer matches, otakrawl picks the element on the new page that is most similar to the
fingerprint, if the similarity is at least 0.55. Fingerprints are keyed by domain and by the
query, or by `identifier=` when you give one, and are saved in `.otakrawl_adaptive.json`. Pass
`store=AdaptiveStore(path)` to a `Selector` (its child selectors inherit it), or assign one to
`Selector.store` for the whole process, to save them elsewhere. Inside a crawl, new fingerprints
are written when the crawl ends rather than on every page, so the disk never holds up a request;
outside an event loop they are written at once. `store.flush()` writes pending ones yourself.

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
from otakrawl.mapper import map_site

urls = await map_site(
    "https://example.com",
    include=["*/blog/*"],     # shell-style patterns; keep a URL if any matches
    exclude=["*/tag/*"],      # ...and none of these do
    limit=5000,
    user_agent="MyBot/1.0 (+https://me.example)",  # default: otakrawl's own
    obey_robots=True,
    delay=0.25,               # seconds between two requests, or the site's Crawl-delay if longer
)
```

`map_site` reads `robots.txt` for `Sitemap:` lines, follows `/sitemap.xml` and nested sitemap
indexes, adds the links on the start page, and returns up to `limit` sorted URLs of the same site.
It is the fastest way to see what a site has before you crawl it. It keeps only the URLs that
`robots.txt` allows, and maps nothing when `robots.txt` cannot be read (a `5xx`, a `429` or a
network error). It stops downloading sitemaps once `limit` URLs are kept, so memory stays bounded
on huge sites; the result is then the first `limit` URLs found, not the alphabetically first.

## Spiders, requests and responses

A spider says where a crawl starts and how each page becomes items and new requests. It never
downloads anything itself.

```python
from otakrawl.core import Item, Request, Spider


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

| Class      | What it is                                                                                                                                                                                                                                                                                                                                                                             |
| ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Request`  | URL, `callback`, `method`, `headers`, `body`, `meta` (data passed between callbacks), `priority`, `depth`, `dont_filter`, and `fetcher` (`"http"` or `"browser"`). `Request.post_json(url, payload)` builds a JSON POST for GraphQL and other APIs.                                                                                                                                    |
| `Response` | `url` (after redirects), `status`, `headers`, `body`, the original `request` and `elapsed`. `.text` decodes the body with the charset from the headers, then `<meta charset>`, then UTF-8. `.header(name)` reads a header whatever its case, and `.mime_type` gives the bare media type (`"application/json"`). Also `.json()`, `.selector`, `.css()`, `.xpath()` and `.follow(href)`. |
| `Item`     | A `dict` that also allows `item.title` access.                                                                                                                                                                                                                                                                                                                                         |

Two requests are duplicates when their method, canonical URL (sorted query, lower-case host, no
fragment) and body are equal. `canonicalize_url()` is exported if you need the same rule.

## Running a crawl

`Engine(spider, ...)` runs one spider to the end. `await engine.run()` returns the items, and
`crawl(spider, ...)` does the same from synchronous code. `engine.stats` counts pages, items,
retries, errors, responses by status, and requests that robots.txt blocked.

```python
from otakrawl.core import Engine
from otakrawl.pipelines import JsonLinesPipeline

engine = Engine(
    BlogSpider(),
    concurrency=8,
    pipelines=[JsonLinesPipeline("posts.jsonl")],
    keep_items=False,          # the pipeline writes them out: don't also keep them in memory
    job_dir="jobs/blog",       # resumable: Ctrl+C now, run again later to continue
    cache_dir=".otakrawl_cache",  # replay responses from disk for 24 hours
)
await engine.run()

async for item in Engine(BlogSpider()).stream():  # items as they come, none kept
    print(item["title"])
```

| Option                                  | Effect                                                                                                                                                                                                                                                                                                                           |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `concurrency`, `max_depth`, `max_pages` | Requests in flight, link depth, page budget. A spider's `custom_settings` override them.                                                                                                                                                                                                                                         |
| `middlewares`, `pipelines`, `fetcher`   | Replace the default stack (see below).                                                                                                                                                                                                                                                                                           |
| `obey_robots=True`                      | Check `robots.txt` before every request.                                                                                                                                                                                                                                                                                         |
| `keep_items=True`                       | Collect items for `run()` to return. Turn it off for large crawls.                                                                                                                                                                                                                                                               |
| `job_dir`                               | If the crawl stops early (Ctrl+C, cancellation, an error), its queue and duplicate filter are saved in this folder, and the next run with it continues from there. A finished crawl clears it. Callbacks must be methods of the spider and `meta` must be JSON to be saved; pages being processed at the stop are fetched again. |
| `cache_dir`                             | Put `HttpCacheMiddleware` first in the stack.                                                                                                                                                                                                                                                                                    |

## Scheduler

`Scheduler(max_depth=3, allowed_domains=None, max_pages=None)` is a priority queue: higher
`priority` first, first-in first-out among equals. `enqueue(request)` returns `False` when the
request is a duplicate, too deep, off-domain or over the page budget. Retries do not count against
`max_pages`, and `dont_filter=True` skips the duplicate check. `pending()` lists the queued
requests without removing them, and `restore()` loads a saved queue.

Requests are queued per site (`host[:port]`). `next_ready(wait_for)` pops the best request whose
site may be contacted now, skipping sites that must still wait; the engine uses it with the
middlewares' `ready_in`, so a slow or rate-limited site never ties up every worker while
requests to other sites wait.

## Fetchers

All fetchers implement `BaseFetcher`: `await fetch(request) -> Response` and `await close()`.

- **`HttpFetcher(timeout=30.0, http2=False, max_body_size=16 MiB, allowed_types=TEXT_TYPES)`**:
  a pooled `httpx.AsyncClient`. Fast, no JavaScript. Bodies are streamed, so a response over
  `max_body_size`, or of a media type outside `allowed_types` (shell patterns; by default text,
  HTML, JSON and XML), is dropped before it is downloaded and raises `ResponseSkipped`. Pass
  `allowed_types=None` to download images or archives, and `max_body_size=None` to lift the cap.
  `http2=True` needs `otakrawl[http2]`. The engine counts skipped responses as
  `skipped_too_large` or `skipped_content_type` in its stats, not as errors.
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

| Hook                                  | Return                                                                    |
| ------------------------------------- | ------------------------------------------------------------------------- |
| `process_request(request)`            | `None` to go on, or a `Response` to skip the fetch                        |
| `process_response(request, response)` | the `Response`, or a `Request` to schedule instead                        |
| `process_exception(request, exc)`     | `None`, or a `Request` to retry                                           |
| `close()`                             | nothing; called once when the crawl ends, to release connections or files |

A middleware that holds requests back can also override three synchronous scheduling hooks:
`ready_in(request)` (seconds before it would let the request through without waiting), `claim(request)`
(the engine has taken it from the queue) and `release(request)` (the engine is done with it). The
engine prefers requests that need not wait, so workers stay busy elsewhere.

Built in:

- **`DefaultHeadersMiddleware(user_agent=None, rotate=False)`**: fills in `User-Agent`, `Accept`
  and `Accept-Language` unless the request set them. With no `user_agent` it sends
  `DEFAULT_USER_AGENT` (`otakrawl/<version> (+https://github.com/HilthonTT/otakrawl)`), so site
  owners can see who is crawling. `rotate=True` (or `rotate_user_agents = True` on a spider) picks
  a common browser identity per request instead; use it only where the site allows it.
- **`RobotsTxtMiddleware(agent="*", unreachable_retry=300.0)`**: downloads each site's `robots.txt`
  once, with the crawler's User-Agent, and answers disallowed requests with a synthetic `403` and
  `meta["robots_blocked"] = True`, without contacting the site. `Content-Signal` lines (such as
  `ai-train=no`) end up in `meta["content_signal"]`. As RFC 9309 asks, a `robots.txt` answering
  `4xx` means no rules, while a `5xx`, a `429` or a network error disallows the whole site
  (`meta["robots_unreachable"] = True`) until `robots.txt` is asked for again
  `unreachable_retry` seconds later.
- **`HttpCacheMiddleware(directory=".otakrawl_cache", expiration=86400, statuses=None)`**: keeps
  `2xx` responses on disk, keyed by method, canonical URL and body, and answers repeats from
  there with `meta["cached"] = True`. Meant for developing spiders; off unless you add it or pass
  `cache_dir` to the engine.
- **`AutoThrottleMiddleware(start_delay=1.0, min_delay=0.25, max_delay=30.0, site_delays=None)`**:
  spaces requests to the same host, however many workers run, while different hosts go in
  parallel. The delay moves toward the server's latency, doubles on `429`/`503`, never drops below
  the host's `site_delays` entry, and waits out any `Retry-After`. While a host must wait, workers
  serve other hosts instead of queueing behind it.
- **`RetryMiddleware(max_retries=2, backoff=1.0, max_backoff=60.0)`**: retries `408`, `429`,
  `500`, `502`, `503`, `504`, `522`, `524` and network errors, at a slightly lower priority, after
  an exponential backoff (`backoff * 2 ** n` seconds, capped, with jitter). The attempt count is
  in `meta["retry_times"]`.

## Item pipelines

Each item passes through the pipelines in order. Subclass `Pipeline` and override `open()`,
`process_item(item)` (return the item, or `None` to drop it) and `close()`, which runs even when
the crawl fails. In a resumable crawl (`job_dir`), `resumed` is `True` when the run continues an
earlier one, and what `get_state()` returns is saved with the job and handed back to
`set_state()` before `open()`: `JsonLinesPipeline` then appends to its file instead of
starting it again, and `DedupePipeline` remembers what it saw before the stop.

```python
from otakrawl.pipelines import CleanTextPipeline, DedupePipeline, JsonLinesPipeline, Pipeline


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
honest `user_agent` with a way to contact you (otakrawl's default names itself, but only you can
say who runs the crawl). While you develop a spider, `cache_dir` keeps you from fetching the
same pages again and again.

## Development

```bash
pip install -e ".[dev]"
pytest -m "not network" --cov   # tests marked "network" call the live APIs
ruff check src tests scripts
ruff format --check src tests scripts
mypy
```

CI runs these on Linux, Windows and macOS for Python 3.10 to 3.14, reports test coverage, and
builds the package. The dev tools are pinned to a minor version, so a new ruff or mypy release
cannot break CI on its own; raise the pins in a change of their own. A
weekly workflow runs the `network` tests against AniList, Jikan and MangaDex, and pushing a
`v*` tag publishes a release to PyPI. See [CONTRIBUTING.md](CONTRIBUTING.md),
[CHANGELOG.md](CHANGELOG.md) and [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). The brand art, generated by `scripts/brand.py`, uses outlines from
[Fredoka](https://fonts.google.com/specimen/Fredoka) and
[M PLUS Rounded 1c](https://fonts.google.com/specimen/M+PLUS+Rounded+1c) (SIL Open Font License).
