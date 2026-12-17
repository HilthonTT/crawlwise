"""Anime and manga sources: record converters, merging, spiders and trackers. All offline."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest

from otakrawl.core import Request
from otakrawl.sources.anime import (
    FIELDS,
    AiringScheduleSpider,
    AniListSpider,
    AniListUserListSpider,
    JikanSpider,
    KitsuSpider,
    MangaDexChapterSpider,
    MangaDexSpider,
    MediaPageSpider,
    chapter_from_mangadex,
    from_anilist,
    from_jikan,
    from_kitsu,
    from_mangadex,
    from_structured,
    lookup,
    mangadex_id,
    merge_media,
    normalize_status,
)

from .conftest import FakeFetcher, html_reply, json_reply, offline, run_spider

ONE_PIECE = "a1c7c817-4e59-43b7-9365-09675a149a6f"

ANILIST_FRIEREN: dict[str, Any] = {
    "id": 154587,
    "idMal": 52991,
    "type": "ANIME",
    "format": "TV",
    "countryOfOrigin": "JP",
    "title": {
        "romaji": "Sousou no Frieren",
        "english": "Frieren: Beyond Journey's End",
        "native": "葬送のフリーレン",
    },
    "synonyms": ["Frieren at the Funeral"],
    "status": "FINISHED",
    "episodes": 28,
    "season": "FALL",
    "seasonYear": 2023,
    "startDate": {"year": 2023, "month": 9, "day": 29},
    "averageScore": 90,
    "genres": ["Adventure", "Drama", "Fantasy"],
    "studios": {"nodes": [{"name": "MADHOUSE"}]},
    "staff": {"edges": [{"role": "Original Creator", "node": {"name": {"full": "Kanehito Yamada"}}}]},
    "isAdult": False,
    "coverImage": {"large": "https://img.example/c.jpg"},
    "siteUrl": "https://anilist.co/anime/154587",
}

JIKAN_FRIEREN: dict[str, Any] = {
    "mal_id": 52991,
    "title": "Sousou no Frieren",
    "title_english": "Frieren: Beyond Journey's End",
    "title_japanese": "葬送のフリーレン",
    "type": "TV",
    "status": "Finished Airing",
    "episodes": 28,
    "season": "fall",
    "year": 2023,
    "aired": {"from": "2023-09-29T00:00:00+00:00"},
    "score": 9.3,
    "genres": [{"name": "Adventure"}],
    "studios": [{"name": "Madhouse"}],
    "rating": "PG-13 - Teens 13 or older",
    "url": "https://myanimelist.net/anime/52991",
}

#: A Kitsu search reply, trimmed from a real one; mappings for two titles share ``included``.
KITSU_PAGE: dict[str, Any] = {
    "data": [
        {
            "id": "46474",
            "type": "anime",
            "attributes": {
                "slug": "sousou-no-frieren",
                "canonicalTitle": "Sousou no Frieren",
                "titles": {
                    "en": "Frieren: Beyond Journey’s End",
                    "en_jp": "Sousou no Frieren",
                    "ja_jp": "葬送のフリーレン",
                },
                "abbreviatedTitles": ["Frieren at the Funeral"],
                "subtype": "TV",
                "status": "finished",
                "startDate": "2023-09-29",
                "averageRating": "88.87",
                "episodeCount": 28,
                "nsfw": False,
                "ageRating": "PG",
                "posterImage": {"large": "https://media.kitsu.app/poster.jpeg"},
            },
            "relationships": {
                "mappings": {"data": [{"type": "mappings", "id": "1"}, {"type": "mappings", "id": "2"}]}
            },
        },
        {
            "id": "50000",
            "type": "anime",
            "attributes": {"canonicalTitle": "Sousou no Frieren 2", "subtype": "TV", "status": "upcoming"},
            "relationships": {"mappings": {"data": [{"type": "mappings", "id": "3"}]}},
        },
    ],
    "included": [
        {
            "id": "1",
            "type": "mappings",
            "attributes": {"externalSite": "myanimelist/anime", "externalId": "52991"},
        },
        {
            "id": "2",
            "type": "mappings",
            "attributes": {"externalSite": "anilist/anime", "externalId": "154587"},
        },
        {
            "id": "3",
            "type": "mappings",
            "attributes": {"externalSite": "myanimelist/anime", "externalId": "59978"},
        },
    ],
    "links": {"next": "https://kitsu.app/api/edge/anime?page%5Boffset%5D=2"},
}

#: A MangaDex chapter as the feed returns it with ``includes[]=scanlation_group``.
MANGADEX_CHAPTER: dict[str, Any] = {
    "id": "c0ffee00-0000-4000-8000-000000000001",
    "type": "chapter",
    "attributes": {
        "volume": None,
        "chapter": "1201",
        "title": "Shuri",
        "translatedLanguage": "en",
        "externalUrl": "https://mangaplus.shueisha.co.jp/viewer/1031265",
        "publishAt": "2026-12-06T15:10:14+00:00",
        "pages": 0,
    },
    "relationships": [
        {"id": "g1", "type": "scanlation_group", "attributes": {"name": "MangaPlus"}},
        {"id": ONE_PIECE, "type": "manga"},
        {"id": "u1", "type": "user"},
    ],
}


# --- records -----------------------------------------------------------------------------


def test_every_converter_gives_the_full_field_set() -> None:
    records = [
        from_anilist(ANILIST_FRIEREN),
        from_jikan(JIKAN_FRIEREN, "anime"),
        from_kitsu(KITSU_PAGE["data"][0], KITSU_PAGE["included"]),
        from_mangadex({"id": "x", "attributes": {"title": {"en": "X"}}}),
    ]
    for record in records:
        assert tuple(record) == FIELDS


def test_scores_use_one_scale() -> None:
    assert from_anilist(ANILIST_FRIEREN)["score"] == 90
    assert from_jikan(JIKAN_FRIEREN, "anime")["score"] == 93  # 9.3 / 10
    assert from_kitsu(KITSU_PAGE["data"][0])["score"] == 89  # "88.87" / 100


def test_kitsu_record_takes_only_its_own_mappings() -> None:
    first, second = (from_kitsu(d, KITSU_PAGE["included"]) for d in KITSU_PAGE["data"])
    assert first["ids"] == {"kitsu": "46474", "mal": 52991, "anilist": 154587}
    assert second["ids"]["mal"] == 59978
    assert "anilist" not in second["ids"] or second["ids"]["anilist"] is None
    assert first["title_native"] == "葬送のフリーレン"
    assert first["url"] == "https://kitsu.app/anime/sousou-no-frieren"
    assert (first["status"], second["status"]) == ("finished", "not_yet_released")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("FINISHED", "finished"),
        ("Finished Airing", "finished"),
        ("current", "releasing"),
        ("tba", "not_yet_released"),
    ],
)
def test_normalize_status(raw: str, expected: str) -> None:
    assert normalize_status(raw) == expected


def test_records_from_three_sources_merge_into_one() -> None:
    merged = merge_media(
        [
            from_anilist(ANILIST_FRIEREN),
            from_jikan(JIKAN_FRIEREN, "anime"),
            from_kitsu(KITSU_PAGE["data"][0], KITSU_PAGE["included"]),
        ]
    )
    assert len(merged) == 1
    ids = merged[0]["ids"]
    assert (ids["anilist"], ids["mal"], ids["kitsu"]) == (154587, 52991, "46474")


def test_merge_is_idempotent() -> None:
    once = merge_media([from_anilist(ANILIST_FRIEREN), from_jikan(JIKAN_FRIEREN, "anime")])
    assert merge_media(once) == once


def test_structured_data_record() -> None:
    data = {"json_ld": [{"@type": "TVSeries", "name": "Frieren", "image": "/img/f.jpg"}], "meta": {}}
    record = from_structured(data, "https://site.example/anime/frieren")
    assert record is not None
    assert record["title"] == "Frieren"
    assert record["cover_url"] == "https://site.example/img/f.jpg"


# --- API spiders ---------------------------------------------------------------------------


def _api(request: Request) -> tuple[int, str, Any]:
    """Five pages on every API, one title per page."""
    u = urlsplit(request.url)
    q = parse_qs(u.query)
    if u.hostname == "graphql.anilist.co":
        n = json.loads(request.body or b"{}")["variables"]["page"]
        media = [{"id": 1000 + n, "type": "ANIME", "title": {"romaji": f"Show {n}"}, "seasonYear": 2023}]
        return json_reply({"data": {"Page": {"pageInfo": {"hasNextPage": n < 5}, "media": media}}})
    if u.hostname == "api.jikan.moe":
        n = int(q["page"][0])
        data = [{"mal_id": 2000 + n, "title": f"Jikan {n}", "year": 2023}]
        return json_reply({"data": data, "pagination": {"has_next_page": n < 5}})
    if u.hostname == "api.mangadex.org":
        offset = int(q["offset"][0])
        data = [{"id": f"md{offset}", "attributes": {"title": {"en": f"MD {offset}"}}}]
        return json_reply({"result": "ok", "total": 1000, "data": data})
    return json_reply({}, status=404)


def test_anilist_pages() -> None:
    fetcher = FakeFetcher(_api)
    items, _ = run_spider(AniListSpider(search="x", pages=3), fetcher)
    assert len(fetcher.requests) == 3
    assert [i["title"] for i in items] == ["Show 1", "Show 2", "Show 3"]


def test_jikan_pages() -> None:
    fetcher = FakeFetcher(_api)
    items, _ = run_spider(JikanSpider(search="x", pages=2), fetcher)
    assert len(fetcher.requests) == len(items) == 2


def test_mangadex_offsets_step_by_limit() -> None:
    fetcher = FakeFetcher(_api)
    run_spider(MangaDexSpider(pages=3, limit=10), fetcher)
    assert [parse_qs(urlsplit(u).query)["offset"][0] for u in fetcher.urls] == ["0", "10", "20"]


def test_anilist_error_reply_is_reported() -> None:
    fetcher = FakeFetcher(lambda r: json_reply({"errors": [{"message": "Too many"}], "data": None}))
    items, engine = run_spider(AniListSpider(search="x"), fetcher)
    assert items == []
    assert engine.stats["errors"] == 1


def test_kitsu_spider_reads_a_page_and_follows_next() -> None:
    def kitsu(request: Request) -> tuple[int, str, Any]:
        offset = int(parse_qs(urlsplit(request.url).query)["page[offset]"][0])
        return 200, "application/vnd.api+json", KITSU_PAGE if offset == 0 else {"data": [], "links": {}}

    fetcher = FakeFetcher(kitsu)
    items, _ = run_spider(KitsuSpider(search="frieren", pages=3), fetcher)
    assert len(fetcher.requests) == 2  # page 2 has no "next" link
    assert fetcher.requests[0].headers["Accept"] == "application/vnd.api+json"
    query = parse_qs(urlsplit(fetcher.urls[0]).query)
    assert query["filter[text]"] == ["frieren"] and "sort" not in query
    assert [i["ids"]["kitsu"] for i in items] == ["46474", "50000"]


def test_kitsu_skips_adult_titles_unless_asked() -> None:
    adult = {"data": [{"id": "9", "type": "anime", "attributes": {"canonicalTitle": "X", "nsfw": True}}]}
    items, _ = run_spider(KitsuSpider(), FakeFetcher(lambda r: json_reply(adult)))
    assert items == []
    items, _ = run_spider(KitsuSpider(include_adult=True), FakeFetcher(lambda r: json_reply(adult)))
    assert len(items) == 1


@pytest.mark.parametrize(
    "make",
    [
        lambda: AniListSpider(kind="tv"),
        lambda: AniListSpider(season="autumn"),
        lambda: JikanSpider(pages=0),
        lambda: KitsuSpider(kind="novel"),
    ],
)
def test_bad_arguments_are_rejected_up_front(make: Any) -> None:
    with pytest.raises(ValueError):
        make()


def test_arguments_are_tolerant() -> None:
    assert "/top/manga" in JikanSpider(kind=" Manga ")._page(1).url
    assert AniListSpider(per_page=0).variables["perPage"] == 1


# --- lookup ---------------------------------------------------------------------------------


def test_lookup_refuses_mangadex_for_anime() -> None:
    with pytest.raises(ValueError):
        asyncio.run(lookup("x", kind="anime", sources=["mangadex"]))


def test_lookup_takes_a_single_source_name() -> None:
    fetcher = FakeFetcher(_api)
    records = asyncio.run(lookup("x", sources="jikan", **offline(fetcher)))
    assert fetcher.urls and all("api.jikan.moe" in u for u in fetcher.urls)
    assert [r["source"] for r in records] == ["jikan"]


def test_structured_data_record_with_a_malformed_image() -> None:
    data = {"json_ld": [{"@type": "TVSeries", "name": "Frieren", "image": "http://[oops/"}], "meta": {}}
    record = from_structured(data, "https://site.example/anime/frieren")
    assert record is not None and record["cover_url"] is None


def test_lookup_reports_a_broken_source_and_keeps_the_rest(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: Request) -> tuple[int, str, Any]:
        return json_reply({}, status=500) if "jikan" in request.url else _api(request)

    fetcher = FakeFetcher(handler)
    with caplog.at_level(logging.WARNING, logger="otakrawl"):
        records = asyncio.run(lookup("x", sources=["anilist", "jikan", "anilist"], **offline(fetcher)))
    assert sum("anilist" in u for u in fetcher.urls) == 1  # each source once
    assert any("jikan" in m and "status_500" in m for m in caplog.messages)
    assert any(r["source"] == "anilist" for r in records)


# --- MediaPageSpider ------------------------------------------------------------------------

SITE = {
    "https://www.site.example/": html_reply(
        '<a href="https://site.example/anime/a/1">a</a><a href="/anime/cover.jpg">img</a>'
    ),
    "https://site.example/anime/a/1": html_reply('<a href="https://site.example/anime/b/2">next</a><p>x</p>'),
    "https://site.example/anime/b/2": html_reply("<p>also nothing</p>"),
    "https://www.site.example/anime/cover.jpg": (200, "image/jpeg", b"\x89PNG"),
}


def _site(request: Request) -> tuple[int, str, Any]:
    return SITE.get(request.url, html_reply("", status=404))


class FailingAI:
    async def extract_response(self, response: Any, schema: Any, prompt: Any) -> Any:
        raise RuntimeError("API down")


class GuessingAI:
    async def extract_response(self, response: Any, schema: Any, prompt: Any) -> Any:
        return [{"title": "Frieren", "kind": "manga", "status": "Finished Airing"}]


def test_media_pages_follow_links_even_when_ai_fails() -> None:
    fetcher = FakeFetcher(_site)
    spider = MediaPageSpider(
        ["https://www.site.example/"], follow=["*/anime/*"], items=["*/anime/*"], ai=cast(Any, FailingAI())
    )
    run_spider(spider, fetcher)
    assert "https://site.example/anime/a/1" in fetcher.urls  # www start, bare-domain links
    assert "https://site.example/anime/b/2" in fetcher.urls


def test_media_pages_from_ai() -> None:
    spider = MediaPageSpider(
        ["https://www.site.example/"],
        follow=["*/anime/*"],
        items=["*/anime/*"],
        kind="anime",
        ai=cast(Any, GuessingAI()),
    )
    items, _ = run_spider(spider, FakeFetcher(_site))
    assert items
    assert "https://www.site.example/anime/cover.jpg" not in [i["url"] for i in items]
    assert all(i["kind"] == "anime" for i in items)  # the caller's kind beats the AI's guess
    assert items[0]["status"] == "finished"


# --- tracking -------------------------------------------------------------------------------


def test_airing_schedule_window_and_records() -> None:
    start = datetime(2026, 1, 5, tzinfo=timezone.utc)
    slot = {"airingAt": 1767600000, "episode": 11, "media": dict(ANILIST_FRIEREN)}
    adult = {
        "airingAt": 1767600001,
        "episode": 1,
        "media": {"id": 1, "isAdult": True, "title": {"romaji": "X"}},
    }
    reply = {"data": {"Page": {"pageInfo": {"hasNextPage": False}, "airingSchedules": [slot, adult]}}}
    fetcher = FakeFetcher(lambda r: json_reply(reply))
    items, _ = run_spider(AiringScheduleSpider(days=2, start=start), fetcher)
    sent = json.loads(fetcher.requests[0].body or b"{}")["variables"]
    assert sent == {"from": 1767571200, "to": 1767744000, "page": 1}
    assert items == [
        {
            "source": "anilist",
            "episode": 11,
            "airing_at": "2026-01-05T08:00:00+00:00",
            "media": from_anilist(ANILIST_FRIEREN),
        }
    ]


def test_airing_schedule_needs_an_aware_start() -> None:
    with pytest.raises(ValueError):
        AiringScheduleSpider(start=datetime(2026, 1, 5))
    with pytest.raises(ValueError):
        AiringScheduleSpider(days=0)


def test_user_list_skips_custom_lists_and_filters_status() -> None:
    entry = {
        "status": "COMPLETED",
        "score": 0,
        "progress": 28,
        "updatedAt": 1700000000,
        "completedAt": {"year": 2024, "month": 3, "day": 22},
        "media": ANILIST_FRIEREN,
    }
    lists = [
        {"isCustomList": False, "entries": [entry, dict(entry, status="PLANNING", score=85)]},
        {"isCustomList": True, "entries": [entry]},
    ]
    reply = {"data": {"MediaListCollection": {"lists": lists}}}
    fetcher = FakeFetcher(lambda r: json_reply(reply))
    items, _ = run_spider(AniListUserListSpider("someone", statuses=["completed"]), fetcher)
    sent = json.loads(fetcher.requests[0].body or b"{}")["variables"]
    assert sent == {"user": "someone", "type": "ANIME"}  # no $page in this query
    assert len(items) == 1
    assert items[0]["status"] == "completed"
    assert items[0]["score"] is None  # 0 means "not scored" on AniList
    assert items[0]["completed"] == "2024-03-22"
    assert items[0]["media"]["ids"]["anilist"] == 154587


def test_user_list_arguments() -> None:
    with pytest.raises(ValueError):
        AniListUserListSpider("  ")
    with pytest.raises(ValueError):
        AniListUserListSpider("someone", statuses=["watching"])


@pytest.mark.parametrize(
    "value",
    [ONE_PIECE, f"https://mangadex.org/title/{ONE_PIECE}/one-piece", ONE_PIECE.upper()],
)
def test_mangadex_id(value: str) -> None:
    assert mangadex_id(value) == ONE_PIECE


def test_mangadex_id_rejects_other_text() -> None:
    with pytest.raises(ValueError):
        mangadex_id("one piece")


def test_chapter_record() -> None:
    record = chapter_from_mangadex(MANGADEX_CHAPTER)
    assert record["manga_id"] == ONE_PIECE
    assert (record["chapter"], record["number"]) == ("1201", 1201)
    assert record["groups"] == ["MangaPlus"]
    assert record["external"] is True
    assert record["url"] == "https://mangaplus.shueisha.co.jp/viewer/1031265"


def test_chapter_spider_query_and_paging() -> None:
    def feed(request: Request) -> tuple[int, str, Any]:
        return json_reply({"result": "ok", "total": 250, "data": [MANGADEX_CHAPTER]})

    fetcher = FakeFetcher(feed)
    items, _ = run_spider(MangaDexChapterSpider(ONE_PIECE, languages=["en", "fr"], pages=5), fetcher)
    assert len(fetcher.requests) == 3  # 250 chapters at 100 a page
    q = parse_qs(urlsplit(fetcher.urls[0]).query)
    assert urlsplit(fetcher.urls[0]).path == f"/manga/{ONE_PIECE}/feed"
    assert q["translatedLanguage[]"] == ["en", "fr"]
    assert q["order[chapter]"] == ["desc"]
    assert "pornographic" in q["contentRating[]"]
    assert len(items) == 3


def test_chapter_spider_reports_api_errors() -> None:
    fetcher = FakeFetcher(lambda r: json_reply({"result": "error", "errors": [{"detail": "bad"}]}))
    items, engine = run_spider(MangaDexChapterSpider(ONE_PIECE), fetcher)
    assert items == [] and engine.stats["errors"] == 1
