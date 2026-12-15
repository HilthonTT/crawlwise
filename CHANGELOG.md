# Changelog

All notable changes to otakrawl are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Kitsu: `KitsuSpider` and `from_kitsu`, with MyAnimeList and AniList IDs from Kitsu's mappings.
  Kitsu's robots.txt disallows its API, so the spider needs `obey_robots=False` and `lookup`
  leaves it out.
- `AiringScheduleSpider`: episodes airing in a time window, from AniList.
- `AniListUserListSpider`: a user's public anime or manga list.
- `MangaDexChapterSpider`: a manga's chapters by language, with scanlation groups and links to
  official readers.
- CLI: `otakrawl anime airing`, `otakrawl anime list` and `otakrawl manga chapters`.
- `ApiSpider` and `AniListApiSpider` base classes for new JSON API sources.
- A test suite, CI on Linux, Windows and macOS, a weekly check of the live APIs, and releases
  to PyPI from version tags.
- Test coverage in CI.
- `HttpFetcher(max_body_size=..., allowed_types=...)`: bodies are streamed, and oversized or binary
  responses are dropped before download with `ResponseSkipped` (counted as `skipped_*` in stats).
- The `http2` extra, and a clear error when `HttpFetcher(http2=True)` lacks it.
- Resumable crawls: `Engine(job_dir=...)` saves the queue and duplicate filter when a crawl stops
  early, and the next run continues from there.
- `HttpCacheMiddleware` and `Engine(cache_dir=...)`, plus `--cache DIR` on the command line:
  replay responses from disk while developing spiders.
- `Engine.stream()` yields items as they are produced; `Engine(keep_items=False)` stops collecting
  them, for crawls whose items a pipeline already writes out.
- `BaseMiddleware.close()`, called once when a crawl ends to release connections or files.
- `map_site(user_agent=..., obey_robots=..., delay=...)`.

### Fixed

- Resuming a crawl no longer wipes the earlier output: `JsonLinesPipeline` appends when the run
  continues a saved job, and `DedupePipeline` keeps what it saw. Pipelines get `resumed`,
  `get_state()` and `set_state()` for this, and the state is saved in the job folder.
- A slow or throttled site no longer holds up the others. The scheduler keeps one queue per site
  and the engine skips sites that must still wait, through the new middleware hooks `ready_in`,
  `claim` and `release`. Before, every worker could end up waiting on one site's delay while
  requests to idle sites sat in the queue.
- A damaged `state.json` in a job folder raises a `ValueError` that says so.

### Changed

- The project is renamed from crawlwise to **otakrawl**: install `otakrawl`, import `otakrawl`,
  run `otakrawl`. `CrawlwiseError` is now `OtakrawlError`, and adaptive-selector fingerprints
  are stored in `.otakrawl_adaptive.json`.
- New logo and banner.
- `RetryMiddleware` waits with exponential backoff between attempts (`backoff`, `max_backoff`).
- Idle engine workers wait on a condition instead of polling every second.
- `map_site` obeys robots.txt, identifies itself, paces its requests and stops once it has `limit`
  URLs. With a large site the result is the first `limit` URLs found, not the alphabetically
  first.
- Adaptive selectors: candidates are pruned with cheap upper bounds before the exact comparison,
  so recovery on large pages is much faster with the same result. Inside an event loop,
  fingerprints are written when the crawl ends instead of on every change, and `Selector(store=...)`
  sets a store per selector.
- **robots.txt follows RFC 9309 on errors:** a `5xx`, a `429` or a network error now disallows
  the site (`meta["robots_unreachable"]`) and is retried after `unreachable_retry` seconds;
  before, it allowed everything. robots.txt is fetched over one shared client with the crawler's
  User-Agent.
- **The default User-Agent is now `otakrawl/<version> (+https://github.com/HilthonTT/otakrawl)`**
  instead of a rotating browser identity, and robots.txt rules for `otakrawl` apply to it.
  Rotation is opt-in: `rotate_user_agents = True` on a spider, or
  `DefaultHeadersMiddleware(rotate=True)`.
- Dev tools are pinned to a minor version; `scripts/` is linted and formatted in CI.

### Earlier work

Before the rename, as crawlwise and installable from git only: the async engine, scheduler, HTTP
and browser fetchers, downloader middlewares, item pipelines, adaptive selectors, Markdown
conversion, the site mapper, Claude-powered extraction and browser agent, anime and manga
sources (AniList, Jikan, MangaDex, websites) and the command line.
