"""Spiders for anime and manga metadata: four JSON APIs, and any website with title pages."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urlsplit

from ... import __version__
from ...core.engine import Engine
from ...core.models import Request, Response
from ...core.spider import Spider
from ...exceptions import SourceError
from ...parsing.structured import structured_data
from .records import (
    MediaRecord,
    from_anilist,
    from_jikan,
    from_kitsu,
    from_mangadex,
    from_structured,
    merge_media,
    new_record,
    normalize_status,
)

if TYPE_CHECKING:
    from ...ai.extract import AIExtractor

log = logging.getLogger(__name__)

#: Honest identification (MangaDex forbids spoofed User-Agents). Override it with
#: your own contact details, e.g. "mytool/1.0 (+https://example.org/bot)".
API_USER_AGENT = f"otakrawl/{__version__} (anime-manga metadata crawler; python-httpx)"

KINDS = ("anime", "manga")
SEASONS = ("winter", "spring", "summer", "fall")
#: Media types worth parsing as pages ("" when the server sends no Content-Type).
_HTML_TYPES = ("", "text/html", "application/xhtml+xml")


def _choice(name: str, value: str, options: tuple[str, ...]) -> str:
    """``value`` lower-cased, or a ValueError naming the options (the APIs' own errors are vaguer)."""
    v = value.strip().lower()
    if v not in options:
        raise ValueError(f"{name} must be one of {', '.join(options)}; got {value!r}")
    return v


def _clamp(value: int, high: int) -> int:
    return max(1, min(value, high))


# --- JSON APIs -----------------------------------------------------------------


class ApiSpider(Spider):
    """Base for JSON API spiders: honest UA, one worker, numbered pages.

    Subclasses build the request for page ``n`` in :meth:`_page`, and read one
    decoded page in :meth:`_check` (optional), :meth:`_records` and :meth:`_has_next`.
    """

    user_agent = API_USER_AGENT

    def __init__(self, pages: int) -> None:
        if pages < 1:
            raise ValueError(f"pages must be at least 1, got {pages}")
        self.pages = pages
        # One host per spider: parallel workers would only queue on the throttle.
        # Page n is requested at depth n-1.
        self.custom_settings = {"concurrency": 1, "max_depth": pages - 1}

    def _page(self, n: int) -> Request:
        raise NotImplementedError

    def _check(self, data: dict[str, Any]) -> None:
        """Raise :class:`SourceError` if ``data`` is an error reply that came with status 200."""

    def _records(self, data: dict[str, Any]) -> Iterator[dict[str, Any]]:
        raise NotImplementedError

    def _has_next(self, data: dict[str, Any], n: int) -> bool:
        raise NotImplementedError

    def _get(self, url: str, n: int, accept: str = "application/json") -> Request:
        """A GET request for page ``n``."""
        return Request(url, headers={"Accept": accept}, callback=self.parse, depth=n - 1, meta={"page": n})

    def start_requests(self) -> Iterator[Request]:
        yield self._page(1)

    def parse(self, response: Response) -> Iterator[dict[str, Any] | Request]:  # type: ignore[override]
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceError(f"{response.url} did not return JSON") from exc
        if not isinstance(data, dict):
            raise SourceError(f"{response.url} returned JSON that is not an object")
        self._check(data)
        yield from self._records(data)
        n = response.request.meta["page"]
        if n < self.pages and self._has_next(data, n):
            yield self._page(n + 1)


#: The Media fields every AniList query asks for: enough for :func:`from_anilist`.
ANILIST_MEDIA_FIELDS = """
      id idMal type format status title { romaji english native } synonyms
      episodes chapters volumes season seasonYear startDate { year month day }
      averageScore genres countryOfOrigin isAdult siteUrl coverImage { large }
      studios(isMain: true) { nodes { name } }
      staff(perPage: 6, sort: RELEVANCE) { edges { role node { name { full } } } }"""


class AniListApiSpider(ApiSpider):
    """Base for AniList GraphQL spiders: endpoint, rate limit, POST requests and errors.

    Subclasses set :attr:`QUERY` and :attr:`variables`; ``page`` is added per request.
    """

    ENDPOINT = "https://graphql.anilist.co"
    allowed_domains = ["graphql.anilist.co"]
    # 30 requests/minute -> one every 2 s, plus a margin.
    site_delays = {"graphql.anilist.co": 2.1}
    QUERY = ""

    def __init__(self, pages: int) -> None:
        super().__init__(pages)
        self.variables: dict[str, Any] = {}

    def _variables(self, n: int) -> dict[str, Any]:
        return {**self.variables, "page": n}

    def _page(self, n: int) -> Request:
        body = {"query": self.QUERY, "variables": self._variables(n)}
        return Request.post_json(self.ENDPOINT, body, callback=self.parse, depth=n - 1, meta={"page": n})

    def _check(self, data: dict[str, Any]) -> None:
        errors = data.get("errors")
        if errors:
            first = errors[0] if isinstance(errors, list) else errors
            message = first.get("message") if isinstance(first, dict) else first
            raise SourceError(f"AniList error: {message}")

    @staticmethod
    def _page_data(data: dict[str, Any]) -> dict[str, Any]:
        """The ``Page`` object of a paginated query."""
        return (data.get("data") or {}).get("Page") or {}

    def _has_next(self, data: dict[str, Any], n: int) -> bool:
        return bool((self._page_data(data).get("pageInfo") or {}).get("hasNextPage"))


class AniListSpider(AniListApiSpider):
    """Search AniList, or list a season or the most popular titles.

    Examples::

        AniListSpider(search="frieren")
        AniListSpider(kind="manga", search="dungeon meshi")
        AniListSpider(season="fall", year=2023, pages=3)
    """

    name = "anilist"
    QUERY = (
        """
query ($page: Int, $perPage: Int, $type: MediaType, $search: String, $season: MediaSeason,
       $year: Int, $adult: Boolean, $sort: [MediaSort]) {
  Page(page: $page, perPage: $perPage) {
    pageInfo { hasNextPage }
    media(type: $type, search: $search, season: $season, seasonYear: $year,
          isAdult: $adult, sort: $sort) {"""
        + ANILIST_MEDIA_FIELDS
        + """
    }
  }
}"""
    )

    def __init__(
        self,
        search: str | None = None,
        kind: str = "anime",
        season: str | None = None,
        year: int | None = None,
        pages: int = 1,
        per_page: int = 50,
        include_adult: bool = False,
    ) -> None:
        super().__init__(pages)
        self.variables = {
            "type": _choice("kind", kind, KINDS).upper(),
            "perPage": _clamp(per_page, 50),
            "sort": ["SEARCH_MATCH" if search else "POPULARITY_DESC"],
        }
        if search:
            self.variables["search"] = search
        if season:
            self.variables["season"] = _choice("season", season, SEASONS).upper()
        if year:
            self.variables["year"] = year
        if not include_adult:
            self.variables["adult"] = False

    def _records(self, data: dict[str, Any]) -> Iterator[MediaRecord]:
        for m in self._page_data(data).get("media") or []:
            yield from_anilist(m)


class JikanSpider(ApiSpider):
    """MyAnimeList data through Jikan v4. Without ``search``, lists the top titles."""

    name = "jikan"
    BASE = "https://api.jikan.moe/v4"
    allowed_domains = ["api.jikan.moe"]
    # Under 1 request/second; on 429, Retry and AutoThrottle back off further.
    site_delays = {"api.jikan.moe": 1.2}

    def __init__(
        self,
        search: str | None = None,
        kind: str = "anime",
        pages: int = 1,
        limit: int = 25,
        include_adult: bool = False,
    ) -> None:
        super().__init__(pages)
        self.kind = _choice("kind", kind, KINDS)
        self.path = f"/{self.kind}" if search else f"/top/{self.kind}"
        self.params: dict[str, Any] = {"limit": _clamp(limit, 25)}
        if search:
            self.params["q"] = search
        if not include_adult:
            self.params["sfw"] = "true"

    def _page(self, n: int) -> Request:
        return self._get(f"{self.BASE}{self.path}?{urlencode({**self.params, 'page': n})}", n)

    def _records(self, data: dict[str, Any]) -> Iterator[MediaRecord]:
        for d in data.get("data") or []:
            yield from_jikan(d, self.kind)

    def _has_next(self, data: dict[str, Any], n: int) -> bool:
        return bool((data.get("pagination") or {}).get("has_next_page"))


class KitsuSpider(ApiSpider):
    """Anime and manga from Kitsu. Without ``search``, lists the most popular titles.

    Kitsu records carry the MyAnimeList and AniList IDs of each title, so they
    merge cleanly with the other sources.

    Kitsu documents this API for public use, but kitsu.app's robots.txt disallows
    ``/api/`` for every crawler, so with the default middlewares every request is
    blocked. It runs only in an engine you build with ``obey_robots=False``, a choice
    this library leaves to you; for the same reason it is not one of :data:`SOURCES`.
    """

    name = "kitsu"
    BASE = "https://kitsu.app/api/edge"
    allowed_domains = ["kitsu.app"]
    # No published limit; one request a second is polite.
    site_delays = {"kitsu.app": 1.0}
    #: Kitsu serves JSON:API, and asks clients to say so.
    ACCEPT = "application/vnd.api+json"

    def __init__(
        self,
        search: str | None = None,
        kind: str = "anime",
        pages: int = 1,
        limit: int = 20,
        include_adult: bool = False,
    ) -> None:
        super().__init__(pages)
        self.kind = _choice("kind", kind, KINDS)
        self.limit = _clamp(limit, 20)
        self.include_adult = include_adult
        # A text search sorts by relevance; Kitsu refuses another sort next to it.
        self.params = [
            ("include", "mappings"),
            ("filter[text]", search) if search else ("sort", "popularityRank"),
        ]

    def _page(self, n: int) -> Request:
        window = [("page[limit]", str(self.limit)), ("page[offset]", str((n - 1) * self.limit))]
        return self._get(
            f"{self.BASE}/{self.kind}?{urlencode([*self.params, *window])}", n, accept=self.ACCEPT
        )

    def _records(self, data: dict[str, Any]) -> Iterator[MediaRecord]:
        included = data.get("included") or []
        for d in data.get("data") or []:
            record = from_kitsu(d, included)
            if self.include_adult or not record["is_adult"]:
                yield record

    def _has_next(self, data: dict[str, Any], n: int) -> bool:
        return bool((data.get("links") or {}).get("next"))


class MangaDexSpider(ApiSpider):
    """Manga metadata from MangaDex. Credit MangaDex wherever you show this data."""

    name = "mangadex"
    BASE = "https://api.mangadex.org"
    allowed_domains = ["api.mangadex.org"]
    # The global limit is about 5 requests/second.
    site_delays = {"api.mangadex.org": 0.25}
    #: The API rejects offset + limit above this.
    MAX_WINDOW = 10_000

    def __init__(
        self,
        search: str | None = None,
        pages: int = 1,
        limit: int = 50,
        content_rating: Iterable[str] = ("safe", "suggestive"),
    ) -> None:
        super().__init__(pages)
        self.limit = _clamp(limit, 100)
        # Pairs, because "includes[]" and "contentRating[]" repeat.
        self.params: list[tuple[str, str]] = [("includes[]", x) for x in ("author", "artist", "cover_art")]
        self.params += [("contentRating[]", c) for c in content_rating]
        self.params.append(("order[relevance]", "desc") if search else ("order[followedCount]", "desc"))
        if search:
            self.params.append(("title", search))

    def _page(self, n: int) -> Request:
        window = [("limit", str(self.limit)), ("offset", str((n - 1) * self.limit))]
        return self._get(f"{self.BASE}/manga?{urlencode([*self.params, *window])}", n)

    def _check(self, data: dict[str, Any]) -> None:
        if data.get("result") == "error":
            raise SourceError(f"MangaDex error: {data.get('errors')}")

    def _records(self, data: dict[str, Any]) -> Iterator[MediaRecord]:
        for d in data.get("data") or []:
            yield from_mangadex(d)

    def _has_next(self, data: dict[str, Any], n: int) -> bool:
        end = n * self.limit  # offset of the next page
        return end < (data.get("total") or 0) and end + self.limit <= self.MAX_WINDOW


# --- websites ------------------------------------------------------------------


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


#: JSON Schema for AI extraction of one title (strictify() adds strict-mode rules).
MEDIA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": _nullable({"type": "string", "enum": list(KINDS)}),
        "format": _nullable(
            {
                "type": "string",
                "description": "tv, movie, ova, ona, manga, manhwa, manhua, light_novel, one_shot...",
            }
        ),
        "title": _nullable({"type": "string"}),
        "title_english": _nullable({"type": "string"}),
        "title_native": _nullable({"type": "string", "description": "In the original script, e.g. Japanese"}),
        "alt_titles": {"type": "array", "items": {"type": "string"}},
        "status": _nullable(
            {"type": "string", "enum": ["finished", "releasing", "not_yet_released", "hiatus", "cancelled"]}
        ),
        "episodes": _nullable({"type": "integer"}),
        "chapters": _nullable({"type": "number"}),
        "volumes": _nullable({"type": "integer"}),
        "season": _nullable({"type": "string", "enum": list(SEASONS)}),
        "year": _nullable({"type": "integer"}),
        "score": _nullable({"type": "number", "description": "Rating converted to 0-100"}),
        "genres": {"type": "array", "items": {"type": "string"}},
        "studios": {"type": "array", "items": {"type": "string"}},
        "authors": {"type": "array", "items": {"type": "string"}},
    },
}


class MediaPageSpider(Spider):
    """Crawl an anime/manga website and turn its title pages into records.

    Example::

        MediaPageSpider(["https://site.example/anime/"],
                        follow=["*/anime/*"],          # links worth following
                        items=["*/anime/*/*"],         # pages that describe ONE title
                        ai=AIExtractor(effort="low"))  # optional fallback

    Only links matching ``follow`` are followed (none without it). ``items=None``
    treats every HTML page as a title page. Records come from JSON-LD / OpenGraph
    data. The AI fallback runs only on ``items`` pages without structured data,
    and never when the site's robots.txt sets the content signal ``ai-input=no``.
    """

    name = "media_pages"

    def __init__(
        self,
        start_urls: list[str],
        follow: list[str] | None = None,
        items: list[str] | None = None,
        kind: str | None = None,
        ai: AIExtractor | None = None,
        max_depth: int = 2,
        max_pages: int = 200,
    ) -> None:
        self.start_urls = list(start_urls)
        # Without "www.", so that www.site.example and site.example both stay in scope.
        hosts = (urlsplit(u).hostname for u in self.start_urls)
        self.allowed_domains = sorted({h.removeprefix("www.") for h in hosts if h})
        self.follow = list(follow or [])
        self.items = items
        self.kind = _choice("kind", kind, KINDS) if kind else None
        self.ai = ai
        self.custom_settings = {"max_depth": max_depth, "max_pages": max_pages}

    @staticmethod
    def _matches(url: str, patterns: list[str] | None) -> bool:
        return patterns is None or any(fnmatchcase(url, p) for p in patterns)

    async def parse(self, response: Response) -> AsyncIterator[MediaRecord | Request]:  # type: ignore[override]
        if response.mime_type not in _HTML_TYPES:  # images, PDFs, feeds matched by a pattern
            return
        # Links first: if the AI fallback fails on this page, the crawl still goes on.
        for link in response.selector.links():
            if self.follow and self._matches(link, self.follow):
                yield response.follow(link, callback=self.parse)
        if self._matches(response.url, self.items):
            record = await self._record(response)
            if record is not None:
                yield record

    async def _record(self, response: Response) -> MediaRecord | None:
        record = from_structured(structured_data(response.text), response.url, kind=self.kind)
        if record is None and self.ai is not None:
            record = await self._ai_record(response, self.ai)
        return record

    async def _ai_record(self, response: Response, ai: AIExtractor) -> MediaRecord | None:
        signals = response.request.meta.get("content_signal") or {}
        if signals.get("ai-input") == "no":
            log.info("Skipping AI extraction for %s: site sets ai-input=no", response.url)
            return None
        results = await ai.extract_response(
            response, MEDIA_SCHEMA, prompt="Extract the anime or manga title this page is about."
        )
        found = next((r for r in results if r.get("title")), None)
        if found is None:
            return None
        return new_record(
            "web+ai",
            **{
                **found,
                # The kind the caller asked for wins over the model's guess, as for structured data.
                "kind": self.kind or found.get("kind"),
                "status": normalize_status(found.get("status")),
                "url": response.url,
            },
        )


# --- lookup across sources -----------------------------------------------------

#: Source name -> factory(search, kind, pages).
SOURCES: dict[str, Callable[[str, str, int], Spider]] = {
    "anilist": lambda search, kind, pages: AniListSpider(search=search, kind=kind, pages=pages),
    "jikan": lambda search, kind, pages: JikanSpider(search=search, kind=kind, pages=pages),
    "mangadex": lambda search, kind, pages: MangaDexSpider(search=search, pages=pages),
}
#: Sources that list manga only.
MANGA_ONLY_SOURCES = frozenset({"mangadex"})
#: Engine stats that mean a source did not answer as it should.
_PROBLEM_STATS = ("errors", "retries_dropped", "robots_blocked", "invalid_output")


async def _run_source(source: str, engine: Engine) -> list[MediaRecord]:
    items = await engine.run()
    # The engine logs and counts failed pages instead of raising: report them per source,
    # or a source that failed would look like one that found nothing.
    problems = {
        k: v for k, v in engine.stats.items() if v and (k in _PROBLEM_STATS or k.startswith("status_"))
    }
    if problems:
        log.warning("Source %s had problems: %s", source, problems)
    return [dict(r) for r in items]


async def lookup(
    search: str,
    kind: str = "anime",
    sources: str | Iterable[str] | None = None,
    pages: int = 1,
    **engine_kwargs: Any,
) -> list[MediaRecord]:
    """Search several sources in parallel and return merged records.

    Default sources are AniList and Jikan, plus MangaDex for manga. Each source
    runs in its own engine, so their rate limits never interfere; a failing
    source is logged and skipped.
    """
    kind = _choice("kind", kind, KINDS)
    if sources is None:
        sources = ("anilist", "jikan") + (("mangadex",) if kind == "manga" else ())
    elif isinstance(sources, str):  # one source, not its letters
        sources = (sources,)
    chosen = list(dict.fromkeys(sources))  # each source once, in the given order
    unknown = set(chosen) - set(SOURCES)
    if unknown:
        raise ValueError(f"Unknown source(s): {', '.join(sorted(unknown))}; choose from {', '.join(SOURCES)}")
    manga_only = MANGA_ONLY_SOURCES.intersection(chosen)
    if kind != "manga" and manga_only:
        raise ValueError(f"{', '.join(sorted(manga_only))} only lists manga; use kind='manga' or drop it")

    # Engines are built before anything runs: a bad engine_kwargs fails the whole call at once.
    engines = [Engine(SOURCES[s](search, kind, pages), **engine_kwargs) for s in chosen]
    runs = [_run_source(s, e) for s, e in zip(chosen, engines, strict=True)]
    results = await asyncio.gather(*runs, return_exceptions=True)
    records: list[MediaRecord] = []
    for source, result in zip(chosen, results, strict=True):
        if isinstance(result, BaseException):
            log.warning("Source %s failed: %r", source, result)
        else:
            records += result
    return merge_media(records)
