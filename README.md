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

Every source gives records of one shape, merged across AniList, MyAnimeList (Jikan) and MangaDex.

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

The command line does the same: `otakrawl anime lookup "dungeon meshi" --kind manga`.

## Documentation

The full guide and API reference are at **https://hilthontt.github.io/otakrawl/**:

- [Anime and manga](https://hilthontt.github.io/otakrawl/anime/)
- [Command line](https://hilthontt.github.io/otakrawl/cli/)
- [Parsing](https://hilthontt.github.io/otakrawl/parsing/)
- [Mapping a site](https://hilthontt.github.io/otakrawl/mapping/)
- [Spiders and crawls](https://hilthontt.github.io/otakrawl/crawling/)
- [Downloader](https://hilthontt.github.io/otakrawl/downloader/)
- [Item pipelines](https://hilthontt.github.io/otakrawl/pipelines/)
- [Crawl politely](https://hilthontt.github.io/otakrawl/politeness/)
- [API reference](https://hilthontt.github.io/otakrawl/api/)

## Development

```bash
pip install -e ".[dev]"
pytest -m "not network" --cov   # tests marked "network" call the live APIs; CI needs 85% coverage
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
