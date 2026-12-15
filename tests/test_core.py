"""The engine and the site mapper."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from otakrawl import mapper
from otakrawl.core import Engine, Item, Request, Spider

from .conftest import FakeFetcher, html_reply, offline, run_spider


class OutputSpider(Spider):
    start_urls = ["https://site.example/"]

    async def parse(self, response: Any) -> Any:
        yield [{"a": 1}, Item(b=2)]  # a list yielded from an async generator
        yield "oops"  # not an item: skipped, the rest still counts
        yield 42
        yield {"c": 3}


class StringSpider(Spider):
    start_urls = ["https://site.example/"]

    def parse(self, response: Any) -> Any:
        return "not an item"


def _page(request: Any) -> Any:
    return html_reply("<p>hi</p>")


def test_engine_keeps_items_around_bad_outputs() -> None:
    items, engine = run_spider(OutputSpider(), FakeFetcher(_page))
    assert [dict(i) for i in items] == [{"a": 1}, {"b": 2}, {"c": 3}]
    assert engine.stats["invalid_output"] == 2
    assert engine.stats["errors"] == 0


def test_a_returned_string_is_one_bad_output() -> None:
    _, engine = run_spider(StringSpider(), FakeFetcher(_page))
    assert engine.stats["invalid_output"] == 1


def test_engine_follows_requests_to_max_depth() -> None:
    class Chain(Spider):
        start_urls = ["https://site.example/0"]

        def parse(self, response: Any) -> Any:
            n = int(response.url.rsplit("/", 1)[1])
            yield {"n": n}
            yield response.follow(f"/{n + 1}")

    items, _ = run_spider(Chain(), FakeFetcher(_page), max_depth=2)
    assert sorted(i["n"] for i in items) == [0, 1, 2]


# --- mapper ----------------------------------------------------------------------------------

XXE = b"""<?xml version="1.0"?>
<!DOCTYPE x [<!ENTITY secret SYSTEM "file:///C:/Windows/win.ini">]>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://site.example/a&secret;</loc></url>
  <url><loc>https://site.example/b</loc></url>
</urlset>"""
INDEX = (
    b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    + b"".join(f"<sitemap><loc>https://site.example/sm{i}.xml</loc></sitemap>".encode() for i in range(20))
    + b"</sitemapindex>"
)


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Serve a site with a nested sitemap through httpx.MockTransport; returns the peak load."""
    load: dict[str, Any] = {"now": 0, "peak": 0, "robots": (200, ""), "agents": set()}

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        load["agents"].add(request.headers.get("user-agent"))
        if path == "/robots.txt":
            status, rules = load["robots"]
            return httpx.Response(status, text="Sitemap: https://site.example/index.xml\n" + rules)
        if path == "/sitemap.xml":
            return httpx.Response(200, content=XXE)
        if path == "/index.xml":
            return httpx.Response(200, content=INDEX)
        if path.startswith("/sm"):
            load["now"] += 1
            load["peak"] = max(load["peak"], load["now"])
            await asyncio.sleep(0.01)
            load["now"] -= 1
            n = path[3:-4]
            urlset = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            return httpx.Response(
                200, content=f"{urlset}<url><loc>https://site.example/p{n}</loc></url></urlset>".encode()
            )
        return httpx.Response(200, text="<a href='/c'>c</a>")

    real = httpx.AsyncClient
    monkeypatch.setattr(
        mapper.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    return load


def test_map_site_respects_limit(site: dict[str, Any]) -> None:
    assert len(asyncio.run(mapper.map_site("https://site.example/", limit=5, delay=0))) == 5


def test_map_site_reads_nested_sitemaps_with_a_cap(site: dict[str, Any]) -> None:
    urls = asyncio.run(mapper.map_site("https://site.example/", delay=0))
    assert all(f"https://site.example/p{i}" in urls for i in range(20))
    assert 0 < site["peak"] <= mapper.MAX_CONCURRENT_SITEMAPS


def test_sitemap_entities_are_not_resolved(site: dict[str, Any]) -> None:
    urls = asyncio.run(mapper.map_site("https://site.example/", delay=0))
    assert "https://site.example/b" in urls
    assert not any("fonts" in u or "extensions" in u.lower() for u in urls)


def test_map_site_obeys_robots_and_names_itself(site: dict[str, Any]) -> None:
    site["robots"] = (200, "User-agent: *\nDisallow: /p1\n")
    urls = asyncio.run(mapper.map_site("https://site.example/", delay=0))
    assert "https://site.example/p2" in urls
    assert not any(u.startswith("https://site.example/p1") for u in urls)  # p1 and p10..p19
    assert site["agents"] == {mapper.DEFAULT_USER_AGENT}


def test_map_site_maps_nothing_when_robots_is_unreachable(site: dict[str, Any]) -> None:
    site["robots"] = (503, "")
    assert asyncio.run(mapper.map_site("https://site.example/", delay=0)) == []


def test_map_site_stops_fetching_once_full(site: dict[str, Any]) -> None:
    asyncio.run(mapper.map_site("https://site.example/", limit=1, delay=0))
    # /sitemap.xml alone gives 2 URLs; most of the 20 nested sitemaps are never fetched.
    assert site["peak"] <= mapper.MAX_CONCURRENT_SITEMAPS


def test_middlewares_are_closed_even_when_one_fails() -> None:
    from otakrawl.downloader import BaseMiddleware

    closed: list[str] = []

    class Closes(BaseMiddleware):
        def __init__(self, name: str, fail: bool = False) -> None:
            self.name, self.fail = name, fail

        async def close(self) -> None:
            closed.append(self.name)
            if self.fail:
                raise OSError("cannot close")

    with pytest.raises(OSError):
        run_spider(OutputSpider(), FakeFetcher(_page), middlewares=[Closes("a", fail=True), Closes("b")])
    assert closed == ["a", "b"]


def test_url_helpers() -> None:
    from otakrawl.core.models import url_host, url_origin

    assert url_host("HTTPS://Api.Example:8443/x?y") == "api.example:8443"
    assert url_origin("HTTPS://Api.Example:8443/x?y") == "https://api.example:8443"


# --- engine: retries, streaming, resuming ----------------------------


class Pages(Spider):
    """Page 0 links to pages 1..5; each page gives one item."""

    name = "pages"
    start_urls = ["https://site.example/0"]

    def parse(self, response: Any) -> Any:
        n = int(response.url.rsplit("/", 1)[1])
        yield {"n": n}
        if n == 0:
            for i in range(1, 6):
                yield response.follow(f"/{i}")


def test_retries_wait_for_their_backoff() -> None:
    from otakrawl.downloader import RetryMiddleware

    calls: list[float] = []

    def flaky(request: Any) -> Any:
        calls.append(time.perf_counter())
        return html_reply("busy", 503) if len(calls) == 1 else html_reply("ok")

    spider = Pages()
    spider.start_urls = ["https://site.example/9"]
    fetcher = FakeFetcher(flaky)
    items, engine = run_spider(spider, fetcher, middlewares=[RetryMiddleware(backoff=0.2)])
    assert [i["n"] for i in items] == [9]
    assert engine.stats["retries"] == 1
    assert calls[1] - calls[0] >= 0.2 * 0.75  # backoff with -25% jitter at most


def test_keep_items_off_still_counts_and_pipelines_run() -> None:
    items, engine = run_spider(Pages(), FakeFetcher(_page), keep_items=False)
    assert items == []
    assert engine.stats["items"] == 6


def test_stream_yields_every_item() -> None:
    async def collect() -> list[int]:
        engine = Engine(Pages(), **offline(FakeFetcher(_page)))
        return [item["n"] async for item in engine.stream()]

    assert sorted(asyncio.run(collect())) == [0, 1, 2, 3, 4, 5]


def test_an_interrupted_crawl_resumes_where_it_stopped(tmp_path: Path) -> None:
    job = tmp_path / "job"
    stuck = asyncio.Event()

    class Hangs(FakeFetcher):
        async def fetch(self, request: Any) -> Any:
            if request.url.endswith("/3"):
                stuck.set()
                await asyncio.Event().wait()  # never answers: the crawl is cancelled here
            return await super().fetch(request)

    async def interrupted() -> list[str]:
        fetcher = Hangs(_page)
        task = asyncio.create_task(Engine(Pages(), concurrency=1, job_dir=job, **offline(fetcher)).run())
        await stuck.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return fetcher.urls

    first = asyncio.run(interrupted())
    assert (job / "state.json").exists()

    fetcher = FakeFetcher(_page)
    items, engine = run_spider(Pages(), fetcher, job_dir=job)
    done_before = {u for u in first if not u.endswith("/3")}
    assert not done_before & set(fetcher.urls)  # nothing fetched twice...
    assert {int(u.rsplit("/", 1)[1]) for u in first} | {i["n"] for i in items} == set(range(6))
    assert engine.stats["resumed"] > 0
    assert not (job / "state.json").exists()  # ...and a finished crawl clears its state


def test_a_resumed_crawl_continues_its_output_and_dedupe_state(tmp_path: Path) -> None:
    from otakrawl.pipelines import DedupePipeline, JsonLinesPipeline

    job, out = tmp_path / "job", tmp_path / "out.jsonl"
    stuck = asyncio.Event()

    class Hangs(FakeFetcher):
        async def fetch(self, request: Any) -> Any:
            if request.url.endswith("/3"):
                stuck.set()
                await asyncio.Event().wait()
            return await super().fetch(request)

    def pipelines() -> list[Any]:
        return [DedupePipeline(keys=["n"]), JsonLinesPipeline(out)]

    async def interrupted() -> DedupePipeline:
        pipes = pipelines()
        engine = Engine(Pages(), concurrency=1, job_dir=job, pipelines=pipes, **offline(Hangs(_page)))
        task = asyncio.create_task(engine.run())
        await stuck.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return pipes[0]

    before = asyncio.run(interrupted()).seen
    assert before and out.read_text("utf-8")
    pipes = pipelines()
    run_spider(Pages(), FakeFetcher(_page), job_dir=job, pipelines=pipes)
    assert pipes[0].resumed and before <= pipes[0].seen  # what it saw before the stop came back
    lines = [json.loads(line)["n"] for line in out.read_text("utf-8").splitlines()]
    assert sorted(lines) == [0, 1, 2, 3, 4, 5]  # the first run's lines were kept, none twice


def test_a_new_crawl_starts_its_output_afresh(tmp_path: Path) -> None:
    from otakrawl.pipelines import JsonLinesPipeline

    out = tmp_path / "out.jsonl"
    out.write_text('{"old": 1}\n', "utf-8")
    run_spider(Pages(), FakeFetcher(_page), job_dir=tmp_path / "job", pipelines=[JsonLinesPipeline(out)])
    assert len(out.read_text("utf-8").splitlines()) == 6


def test_a_slow_site_does_not_hold_up_another() -> None:
    from otakrawl.downloader import AutoThrottleMiddleware

    class TwoSites(Spider):
        name = "two"

        def start_requests(self) -> Any:
            for i in range(6):
                yield Request(f"https://slow.test/{i}")
            yield Request("https://fast.test/0")

        def parse(self, response: Any) -> Any:
            yield {"url": response.url}

    fetcher = FakeFetcher(_page)
    throttle = AutoThrottleMiddleware(start_delay=0.1, min_delay=0.1, max_delay=0.1)
    run_spider(TwoSites(), fetcher, concurrency=2, middlewares=[throttle])
    # Before, both workers queued behind slow.test and fast.test came last.
    assert fetcher.urls.index("https://fast.test/0") == 1
    assert not throttle._claims and not throttle._claimed  # every claim was released


def test_a_crawl_that_cannot_start_keeps_the_saved_state(tmp_path: Path) -> None:
    from otakrawl.pipelines import Pipeline

    class Broken(Pipeline):
        async def open(self) -> None:
            raise OSError("disk full")

    from otakrawl.core.jobstate import JobState

    JobState(tmp_path, Pages()).save([Request("https://site.test/a")], {"x"}, 1)
    saved = (tmp_path / "state.json").read_text("utf-8")
    with pytest.raises(OSError):
        run_spider(Pages(), FakeFetcher(_page), job_dir=tmp_path, pipelines=[Broken()])
    assert (tmp_path / "state.json").read_text("utf-8") == saved


def test_a_damaged_job_state_says_so(tmp_path: Path) -> None:
    (tmp_path / "state.json").write_text("{not json", "utf-8")
    with pytest.raises(ValueError, match="damaged"):
        run_spider(Pages(), FakeFetcher(_page), job_dir=tmp_path)


def test_a_job_folder_belongs_to_one_spider(tmp_path: Path) -> None:
    from otakrawl.core.jobstate import JobState

    JobState(tmp_path, Pages()).save([], set(), 0)
    other = Pages()
    other.name = "other"
    with pytest.raises(ValueError, match="belongs to spider"):
        run_spider(other, FakeFetcher(_page), job_dir=tmp_path)


def test_http_cache_replays_responses(tmp_path: Path) -> None:
    first = FakeFetcher(_page)
    run_spider(Pages(), first, cache_dir=tmp_path)
    again = FakeFetcher(_page)
    items, engine = run_spider(Pages(), again, cache_dir=tmp_path)
    assert len(first.requests) == 6
    assert again.requests == []
    assert len(items) == 6 and engine.stats["cached"] == 6


def test_scheduler_serves_the_best_ready_site() -> None:
    from otakrawl.core.scheduler import Scheduler

    sched = Scheduler()
    for url, prio in [("https://a.test/1", 5), ("https://b.test/1", 1), ("https://b.test/2", 0)]:
        sched.enqueue(Request(url, priority=prio))
    waits = {"a.test": 2.0, "b.test": 0.0}

    def wait_for(r: Request) -> float:
        return waits[r.url.split("/")[2]]

    request, wait = sched.next_ready(wait_for)
    assert request is not None and request.url == "https://b.test/1" and wait is None
    waits["b.test"] = 1.0
    assert sched.next_ready(wait_for) == (None, 1.0)  # every site waits: the soonest is given
    assert [r.url for r in sched.pending()] == ["https://a.test/1", "https://b.test/2"]
    assert len(sched) == 2
    assert sched.next_request() is not None and sched.next_request() is not None
    assert sched.next_ready(wait_for) == (None, None) and len(sched) == 0
