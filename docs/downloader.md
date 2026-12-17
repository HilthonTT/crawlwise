# Downloader

## Scheduler

`Scheduler(max_depth=3, allowed_domains=None, max_pages=None)` is a priority queue: higher
`priority` first, first-in first-out among equals. `enqueue(request)` returns `False` when the
request is a duplicate, too deep, off-domain or over the page budget. Retries and redirect hops do not count
against `max_pages`, and `dont_filter=True` skips the duplicate check. `pending()` lists the queued
requests without removing them, and `restore()` loads a saved queue.

Requests are queued per site (`host[:port]`). `next_ready(wait_for)` pops the best request whose
site may be contacted now, skipping sites that must still wait; the engine uses it with the
middlewares' `ready_in`, so a slow or rate-limited site never ties up every worker while
requests to other sites wait.

## Fetchers

All fetchers implement `BaseFetcher`: `await fetch(request) -> Response` and `await close()`.

- **`HttpFetcher(timeout=30.0, http2=False, max_body_size=16 MiB, allowed_types=TEXT_TYPES, follow_redirects=False, total_timeout=120.0)`**:
  a pooled `httpx.AsyncClient`. Fast, no JavaScript. It returns redirects as they are, for
  `RedirectMiddleware` to follow; pass `follow_redirects=True` to use it outside a crawl. Bodies are streamed, so a response over
  `max_body_size`, or of a media type outside `allowed_types` (shell patterns; by default text,
  HTML, JSON and XML), is dropped before it is downloaded and raises `ResponseSkipped`. Pass
  `allowed_types=None` to download images or archives, and `max_body_size=None` to lift the cap.
  `http2=True` needs `otakrawl[http2]`. The engine counts skipped responses as
  `skipped_too_large` or `skipped_content_type` in its stats, not as errors. A fetch that takes
  longer than `total_timeout` seconds in all (a server sending a trickle of bytes) raises
  `TransientFetchError`, which `RetryMiddleware` retries. Repeated response headers are joined
  with `", "`, except `Set-Cookie`, joined with a newline so that each cookie stays whole.
- **`BrowserFetcher(headless=True, wait_selector=None, block_resources=True, idle_timeout_ms=10_000, max_open_pages=4, selector_timeout_ms=15_000)`**:
  renders pages in headless Chromium through Playwright, at most `max_open_pages` at once. Images,
  media and fonts are skipped by default; `wait_selector` waits for an element before the page
  counts as ready, and raises `SelectorNotFound` (not retried) if it does not appear within
  `selector_timeout_ms`. If Chromium crashes, the pages it was rendering are retried and the next
  fetch launches a new browser. The request's headers go only with requests to its own origin, never to
  third-party scripts or trackers the page loads.
- **`FetcherRouter(http=None, browser=None, auto_escalate=True, max_failed_escalations=3)`**: sends each request to the
  fetcher named in `request.fetcher`. A GET whose HTTP response is an HTML `403`, a `503` that is a
  known bot-challenge page, or a near-empty `2xx` JavaScript shell is fetched again in the browser,
  and `request.meta["escalated"]` is set. A `429` or a plain `503` is never escalated: the polite
  answer is to slow down and retry. Nor is a redirect, which Chromium would follow unchecked. The browser starts only when first
  needed; if Playwright is not installed, escalation turns itself off. After
  `max_failed_escalations` escalations in a row to one origin that did not help (the browser
  failed or was blocked too), that origin is no longer escalated; a success resets the count.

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
- **`RobotsTxtMiddleware(agent="*", unreachable_retry=300.0, max_age=86400.0, robots_retries=3, robots_retry_delay=5.0, max_sites=10000)`**: downloads each
  site's `robots.txt` once per `max_age` seconds (24 hours, the most RFC 9309 allows), with the
  crawler's User-Agent, and answers disallowed requests with a synthetic `403` and
  `meta["robots_blocked"] = True`, without contacting the site. `Content-Signal` lines (such as
  `ai-train=no`) end up in `meta["content_signal"]`. As RFC 9309 asks, a `robots.txt` answering
  `4xx` means no rules. A `5xx`, a `429` or a network error first holds the site's requests back
  (workers serve other sites meanwhile) and asks for `robots.txt` again after
  `robots_retry_delay` seconds, doubling, up to `robots_retries` times; only then is the whole
  site disallowed (`meta["robots_unreachable"] = True`) until `robots.txt` is asked for again
  `unreachable_retry` seconds later. Only the first 500 KiB of a `robots.txt` are read, and its
  rules are matched as RFC 9309 says on every Python version (`*` and `$` wildcards, longest
  match wins), by `RobotRules`. A `Crawl-delay` (or `Request-rate`) for the agent goes in
  `meta["crawl_delay"]`, and `AutoThrottleMiddleware` never contacts the host more often.
- **`HttpCacheMiddleware(directory=".otakrawl_cache", expiration=86400, statuses=None, vary=(), cache_private=False)`**:
  keeps `2xx` responses on disk, keyed by method, canonical URL and body, and answers repeats
  from there with `meta["cached"] = True`. `vary=["accept-language"]` adds those request headers
  to the key; the key is fixed when the request is looked up, so a header that
  `DefaultHeadersMiddleware` fills in later still hits. Expired entries are deleted when found, and
  a failed write (a full disk) is logged without losing the page. Requests with an `Authorization` or `Cookie` header are not cached unless
  `cache_private=True`. Meant for developing spiders; off unless you add it or pass `cache_dir` to
  the engine. For `vary` or `cache_private`, put your own instance first in `middlewares`.
- **`AutoThrottleMiddleware(start_delay=1.0, min_delay=0.25, max_delay=30.0, site_delays=None, max_hosts=10000)`**:
  spaces requests to the same host, however many workers run, while different hosts go in
  parallel. The delay moves toward the server's latency, doubles on `429`/`503`, never drops below
  the host's `site_delays` entry or the `Crawl-delay` of its robots.txt, and waits out any
  `Retry-After`. While a host must wait, workers
  serve other hosts instead of queueing behind it. Past `max_hosts` hosts, idle ones are forgotten.
- **`RedirectMiddleware(max_redirects=20)`**: follows `301`, `302`, `303`, `307` and `308` one hop
  at a time. Each hop is a new request that goes through the scheduler and every middleware, as a
  link would: a redirect to another site (outside `allowed_domains`), to a path robots.txt
  disallows or to a page already crawled is not followed, and is counted as `redirects_dropped`.
  The new request keeps the callback, depth, priority and meta, with `meta["redirect_times"]` and
  `meta["redirect_urls"]` added. `301` and `302` turn a POST into a GET, and `303` turns anything
  but HEAD into one; `Authorization` and `Cookie` headers are dropped when a redirect leaves the
  origin. Set `meta["dont_redirect"] = True` to get the `3xx` response in the callback instead.
  Pages fetched in the browser follow their redirects inside Chromium, unchecked.
- **`RetryMiddleware(max_retries=2, backoff=1.0, max_backoff=60.0)`**: retries `408`, `429`,
  `500`, `502`, `503`, `504`, `522`, `524` and network errors (including the browser's timeouts and
  connection failures, raised as `TransientFetchError`), at a slightly lower priority, after
  an exponential backoff (`backoff * 2 ** n` seconds, capped, with jitter). The attempt count is
  in `meta["retry_times"]`. Errors of the request itself (`UnsupportedProtocol`,
  `LocalProtocolError`) are not retried, and a `POST` or `PATCH` is retried after a network
  error only if it never reached the server (a failed connection), unless
  `meta["retry_unsafe"] = True`.
