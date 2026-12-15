# Anime and manga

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

!!! warning

    Kitsu documents its API for public use, but `kitsu.app/robots.txt` disallows `/api/` for
    every crawler. With the default middlewares `KitsuSpider` is therefore blocked, and `lookup`
    does not use it. Running it means an engine with `obey_robots=False`, a choice left to you.
