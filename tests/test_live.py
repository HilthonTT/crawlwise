"""Live checks against the public APIs, to notice when one changes shape.

Deselected by default in CI (``-m "not network"``); the scheduled workflow runs them.
"""

from __future__ import annotations

import asyncio

import pytest

from otakrawl.core import Engine
from otakrawl.sources.anime import AiringScheduleSpider, MangaDexChapterSpider, lookup

pytestmark = pytest.mark.network


def test_lookup_finds_frieren_on_anilist() -> None:
    records = asyncio.run(lookup("Sousou no Frieren", sources=["anilist"]))
    assert any(r["ids"].get("anilist") == 154587 for r in records)


def test_airing_schedule_is_not_empty() -> None:
    items = asyncio.run(Engine(AiringScheduleSpider(days=2, pages=1)).run())
    assert items and items[0]["airing_at"] and items[0]["media"]["title"]


def test_mangadex_chapter_feed() -> None:
    spider = MangaDexChapterSpider("a1c7c817-4e59-43b7-9365-09675a149a6f", pages=1, limit=5)
    items = asyncio.run(Engine(spider).run())
    assert items and all(i["language"] == "en" for i in items)
