# Spiders and crawls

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
lists of them).

Responses with a status of 400 or more do not reach the callback, unless the status is in the
spider's `handle_statuses` (for example `frozenset({404})`) or the request's
`meta["handle_statuses"]`. A request's `errback` receives what ended it instead: the error
response after the last retry, the synthetic `403` of a robots.txt block (with
`meta["robots_blocked"]` or `meta["robots_unreachable"]` set), or the exception of a fetch that
failed for good. Errbacks yield items and requests like callbacks, and followed links inherit
them. Override `start_requests()` for logins, POSTs or computed URLs. The default
`parse` saves each HTML page as Markdown (`url`, `status`, `title`, `markdown`), decodes JSON
responses into `data`, and follows every link.

| Class      | What it is                                                                                                                                                                                                                                                                                                                                                                             |
| ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Request`  | URL, `callback`, `errback`, `method`, `headers`, `body`, `meta` (data passed between callbacks), `priority`, `depth`, `dont_filter`, and `fetcher` (`"http"` or `"browser"`). `Request.post_json(url, payload)` builds a JSON POST for GraphQL and other APIs.                                                                                                                                    |
| `Response` | `url`, `status`, `headers`, `body`, the `request` and `elapsed`. After a redirect, `request` is the last hop's, and `request.meta["redirect_urls"]` lists the URLs before it. `.text` decodes the body with the charset from the headers, then `<meta charset>`, then UTF-8. `.header(name)` reads a header whatever its case, and `.mime_type` gives the bare media type (`"application/json"`). Also `.json()`, `.selector`, `.css()`, `.xpath()` and `.follow(href)`, which resolves `href` against the page's `<base href>` if it has one. |
| `Item`     | A `dict` that also allows `item.title` access.                                                                                                                                                                                                                                                                                                                                         |

Two requests are duplicates when their method, canonical URL (sorted query, lower-case scheme and
host, no default port, no fragment, needless `%` escapes such as `%7E` decoded) and body are
equal. `canonicalize_url()` is exported if you need the same rule.

## Running a crawl

`Engine(spider, ...)` runs one spider to the end. `await engine.run()` returns the items, and
`crawl(spider, ...)` does the same from synchronous code. `engine.stats` counts pages, items,
retries, redirects followed and dropped, errors, responses by status, and requests that robots.txt
blocked.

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

`stream(buffer=100)` holds at most `buffer` items for a consumer that falls behind; past that, the
crawl pauses until the consumer catches up, so memory stays flat.

| Option                                  | Effect                                                                                                                                                                                                                                                                                                                           |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `concurrency`, `max_depth`, `max_pages` | Requests in flight, link depth, page budget. A spider's `custom_settings` override them.                                                                                                                                                                                                                                         |
| `middlewares`, `pipelines`, `fetcher`   | Replace the default stack (see below).                                                                                                                                                                                                                                                                                           |
| `obey_robots=True`                      | Check `robots.txt` before every request.                                                                                                                                                                                                                                                                                         |
| `keep_items=True`                       | Collect items for `run()` to return. Turn it off for large crawls.                                                                                                                                                                                                                                                               |
| `job_dir`                               | If the crawl stops early (Ctrl+C, cancellation, an error), its queue and duplicate filter are saved in this folder, and the next run with it continues from there. A finished crawl clears it. Callbacks must be methods of the spider and `meta` must be JSON to be saved; pages being processed at the stop are fetched again. |
| `cache_dir`                             | Put `HttpCacheMiddleware` first in the stack.                                                                                                                                                                                                                                                                                    |
| `progress_interval=60.0`                | Log a progress line (pages, pages per minute, items, queue, errors) every this many seconds; `None` for none. `engine.progress()` gives the same numbers at any time.                                                                                                                                                         |
