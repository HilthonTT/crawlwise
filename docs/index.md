# otakrawl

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

!!! note

    otakrawl is in **early alpha**: the API may change between releases.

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
