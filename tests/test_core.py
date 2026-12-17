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
from otakrawl.downloader import FetcherRouter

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
    # A default port is the same server: one throttle, one robots.txt.
    assert url_host("http://x.example:80/") == url_host("http://x.example/") == "x.example"
    assert url_origin("https://x.example:443/a") == "https://x.example"
    assert url_host("http://x.example:443/") == "x.example:443"  # not http's default
    assert url_host("http://[::1]:80/") == "[::1]" and url_host("http://[::1]/") == "[::1]"
    assert url_host("http://user:pw@x.example/") == "user:pw@x.example"


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("http://x.example:80/a", "http://x.example/a"),
        ("https://X.example:443", "https://x.example/"),
        ("https://x.example:/a", "https://x.example/a"),
        ("https://x.example/%7Euser/a%2db", "https://x.example/~user/a-b"),
        ("https://x.example/a%2fb", "https://x.example/a%2Fb"),
        ("https://x.example/?b=2&a=1#top", "https://x.example/?a=1&b=2"),
    ],
)
def test_equivalent_urls_are_duplicates(a: str, b: str) -> None:
    from otakrawl.core import canonicalize_url

    assert canonicalize_url(a) == canonicalize_url(b)
    assert Request(a).fingerprint == Request(b).fingerprint


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("http://x.example:8080/", "http://x.example/"),
        ("https://x.example:80/", "https://x.example/"),
        ("https://x.example/a%2Fb", "https://x.example/a/b"),  # an escaped "/" is not a "/"
        ("https://x.example/A", "https://x.example/a"),
    ],
)
def test_different_urls_stay_different(a: str, b: str) -> None:
    from otakrawl.core import canonicalize_url

    assert canonicalize_url(a) != canonicalize_url(b)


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


def test_stream_pauses_the_crawl_while_the_consumer_is_behind() -> None:
    class Many(Spider):
        start_urls = ["https://site.example/"]

        def parse(self, response: Any) -> Any:
            for n in range(50):
                yield {"n": n}

    async def consume() -> tuple[list[int], int]:
        engine = Engine(Many(), **offline(FakeFetcher(_page)))
        seen: list[int] = []
        most_ahead = 0
        async for item in engine.stream(buffer=3):
            seen.append(item["n"])
            await asyncio.sleep(0)  # let the crawl run as far as it may
            await asyncio.sleep(0)
            # Items that left the pipelines but were not consumed yet: the buffer at most,
            # plus the one a worker holds while it waits for room.
            most_ahead = max(most_ahead, engine.stats["items"] - len(seen))
        return seen, most_ahead

    seen, most_ahead = asyncio.run(consume())
    assert seen == list(range(50))
    assert most_ahead <= 3


def test_stream_needs_room_for_one_item() -> None:
    async def go() -> None:
        async for _ in Engine(Pages(), **offline(FakeFetcher(_page))).stream(buffer=0):
            pass

    with pytest.raises(ValueError, match="buffer"):
        asyncio.run(go())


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


def test_a_handled_404_reaches_the_callback() -> None:
    class Lenient(Pages):
        handle_statuses = frozenset({404})

    items, _ = run_spider(Lenient(), FakeFetcher(lambda r: html_reply("gone", 404)))
    assert len(items) == 6


def test_errback_gets_the_last_failed_response() -> None:
    from otakrawl.downloader import RetryMiddleware

    seen: list[int] = []

    class Failing(Spider):
        name = "failing"

        def start_requests(self) -> Any:
            yield Request("https://site.example/x", errback=self.failed)

        def failed(self, failure: Any) -> Any:
            seen.append(failure.status)
            yield {"failed": True}

    fetcher = FakeFetcher(lambda r: html_reply("down", 500))
    items, engine = run_spider(Failing(), fetcher, middlewares=[RetryMiddleware(backoff=0)])
    assert seen == [500] and items == [{"failed": True}]
    assert engine.stats["retries"] == 2


def test_errback_gets_a_failed_fetch() -> None:
    errors: list[Exception] = []

    def refuse(request: Any) -> Any:
        raise httpx.ConnectError("refused")

    class Failing(Spider):
        name = "failing"

        def start_requests(self) -> Any:
            yield Request("https://site.example/x", errback=self.failed)

        def failed(self, failure: Any) -> None:
            errors.append(failure)

    _, engine = run_spider(Failing(), FakeFetcher(refuse))
    assert len(errors) == 1 and isinstance(errors[0], httpx.ConnectError)
    assert engine.stats["errors"] == 1


def test_a_robots_block_is_never_handed_to_the_callback() -> None:
    from otakrawl.core import Response
    from otakrawl.downloader import BaseMiddleware

    class Blocks(BaseMiddleware):
        async def process_request(self, request: Request) -> Response | None:
            request.meta["robots_blocked"] = True
            return Response(request.url, 403, {}, b"", request)

    class Lenient(Pages):
        handle_statuses = frozenset({403})

    failures: list[Any] = []
    spider = Lenient()
    spider.start_requests = lambda: iter([Request("https://site.example/0", errback=failures.append)])  # type: ignore[method-assign]
    items, engine = run_spider(spider, FakeFetcher(_page), middlewares=[Blocks()])
    assert items == [] and engine.stats["robots_blocked"] == 1
    assert [f.status for f in failures] == [403]


def test_an_errback_survives_a_saved_job(tmp_path: Path) -> None:
    from otakrawl.core.jobstate import JobState

    class WithErrback(Pages):
        def failed(self, failure: Any) -> None:
            pass

    spider = WithErrback()
    state = JobState(tmp_path, spider)
    state.save([Request("https://site.example/1", callback=spider.parse, errback=spider.failed)], set(), 1)
    saved = state.load()
    assert saved is not None and saved.requests[0].errback == spider.failed


def test_a_failing_pipeline_drops_only_its_item() -> None:
    from otakrawl.pipelines import Pipeline

    class FailsOnFirst(Pipeline):
        async def process_item(self, item: Any) -> Any:
            if item["n"] == 0:
                raise RuntimeError("boom")
            return item

    # Page 0's item fails, but the links it yields after that item are still followed.
    items, engine = run_spider(Pages(), FakeFetcher(_page), pipelines=[FailsOnFirst()])
    assert sorted(i["n"] for i in items) == [1, 2, 3, 4, 5]
    assert engine.stats["pipeline_errors"] == 1 and engine.stats["errors"] == 0


def test_json_lines_writes_in_batches_and_keeps_order(tmp_path: Path) -> None:
    from otakrawl.pipelines import JsonLinesPipeline

    out = tmp_path / "out.jsonl"

    async def write() -> list[int]:
        pipe = JsonLinesPipeline(out, flush_every=100, flush_interval=3600)
        await pipe.open()
        on_disk = []
        for n in range(250):
            await pipe.process_item(Item(n=n))
            on_disk.append(len(out.read_text("utf-8").splitlines()))
        await pipe.close()
        return on_disk

    on_disk = asyncio.run(write())
    assert on_disk[98] == 0 and on_disk[99] == 100 and on_disk[249] == 200  # whole batches only
    assert [json.loads(line)["n"] for line in out.read_text("utf-8").splitlines()] == list(range(250))


def test_progress_is_logged_while_the_crawl_runs(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    class Slow(FakeFetcher):
        async def fetch(self, request: Any) -> Any:
            await asyncio.sleep(0.03)
            return await super().fetch(request)

    with caplog.at_level(logging.INFO, logger="otakrawl.core.engine"):
        _, engine = run_spider(Pages(), Slow(_page), concurrency=1, progress_interval=0.05)
    lines = [r.getMessage() for r in caplog.records]
    finished = next(i for i, line in enumerate(lines) if line.startswith("Finished"))
    progress = [i for i, line in enumerate(lines) if "/min)" in line]
    assert progress and max(progress) < finished
    assert engine.progress() == {
        "pages": 6,
        "items": 6,
        "queued": 0,
        "in_flight": 0,
        "retries_waiting": 0,
        "errors": 0,
    }


def test_http_cache_keys_vary_by_the_named_headers(tmp_path: Path) -> None:
    from otakrawl.downloader import HttpCacheMiddleware

    en = Request("https://site.example/a", headers={"Accept-Language": "en"})
    ja = Request("https://site.example/a", headers={"accept-language": "ja"})
    plain = HttpCacheMiddleware(tmp_path)
    assert plain.path_for(en) == plain.path_for(ja) == plain.path_for(Request(en.url))  # keys unchanged
    varied = HttpCacheMiddleware(tmp_path, vary=["Accept-Language"])
    assert varied.path_for(en) != varied.path_for(ja)
    assert varied.path_for(en) == varied.path_for(Request(en.url, headers={"ACCEPT-LANGUAGE": "en"}))


def test_http_cache_leaves_logged_in_requests_alone(tmp_path: Path) -> None:
    from otakrawl.downloader import HttpCacheMiddleware

    class LoggedIn(Pages):
        def start_requests(self) -> Any:
            yield Request("https://site.example/9", headers={"Authorization": "Bearer x"})

    run_spider(LoggedIn(), FakeFetcher(_page), cache_dir=tmp_path / "default")
    assert not list((tmp_path / "default").rglob("*.json"))
    cache = HttpCacheMiddleware(tmp_path / "private", cache_private=True)
    run_spider(LoggedIn(), FakeFetcher(_page), middlewares=[cache])
    assert len(list((tmp_path / "private").rglob("*.json"))) == 1


# --- the default parse and the built-in pipelines ---------------------------------------------


def test_default_parse_handles_html_json_and_other_types() -> None:
    pages = {
        "https://site.example/": html_reply(
            "<title>Home</title><main><h1>Hi</h1><a href='/api'>api</a> <a href='/logo.png'>logo</a></main>"
        ),
        "https://site.example/api": (200, "application/json", {"ok": True}),
        "https://site.example/logo.png": (200, "image/png", b"\x89PNG"),
    }

    class Site(Spider):
        name = "site"
        start_urls = ["https://site.example/"]

    items, _ = run_spider(Site(), FakeFetcher(lambda r: pages[r.url]), max_depth=1)
    by_url = {i["url"]: i for i in items}
    assert by_url["https://site.example/"]["title"] == "Home"
    assert by_url["https://site.example/"]["markdown"].startswith("# Hi")
    assert by_url["https://site.example/api"]["data"] == {"ok": True}
    assert by_url["https://site.example/logo.png"]["content_type"] == "image/png"


def test_default_parse_keeps_broken_json_as_its_type() -> None:
    class Api(Spider):
        name = "api"
        start_urls = ["https://site.example/api"]

    items, _ = run_spider(Api(), FakeFetcher(lambda r: (200, "application/json", "{not json")))
    assert items == [{"url": "https://site.example/api", "status": 200, "content_type": "application/json"}]


def test_clean_text_and_dedupe_pipelines() -> None:
    from otakrawl.pipelines import CleanTextPipeline, DedupePipeline

    async def go() -> list[Any]:
        clean, whole, by_url = CleanTextPipeline(), DedupePipeline(), DedupePipeline(keys=["url"])
        cleaned = await clean.process_item(Item(title="  Frieren \n  Beyond ", n=1))
        return [
            cleaned,
            await whole.process_item(Item(a=1, b=2)),
            await whole.process_item(Item(b=2, a=1)),  # same content, other key order
            await by_url.process_item(Item(url="u", x=1)),
            await by_url.process_item(Item(url="u", x=2)),
        ]

    cleaned, first, repeat, url_first, url_repeat = asyncio.run(go())
    assert cleaned == {"title": "Frieren\n  Beyond", "n": 1}  # lines (and indentation) are kept
    assert first is not None and repeat is None
    assert url_first is not None and url_repeat is None
    restored = DedupePipeline()
    restored.set_state(["abc"])
    assert restored.get_state() == ["abc"]


def test_json_lines_must_be_opened_first(tmp_path: Path) -> None:
    from otakrawl.pipelines import JsonLinesPipeline

    with pytest.raises(RuntimeError, match="open"):
        asyncio.run(JsonLinesPipeline(tmp_path / "x.jsonl").process_item(Item(a=1)))
    asyncio.run(JsonLinesPipeline(tmp_path / "x.jsonl").close())  # closing an unopened one is fine


def test_redirect_hops_are_filtered_but_not_counted_against_max_pages() -> None:
    from otakrawl.core import Scheduler

    scheduler = Scheduler(max_pages=1)
    assert scheduler.enqueue(Request("https://site.example/old"))
    hop = Request("https://site.example/new", meta={"redirect_times": 1})
    assert scheduler.enqueue(hop)  # the page budget is spent, but this is the same page
    assert scheduler.scheduled == 1
    assert not scheduler.enqueue(Request("https://site.example/new", meta={"redirect_times": 1}))
    assert not scheduler.enqueue(Request("https://site.example/other"))


# --- robustness: pipelines, shutdown, job state, checkpoints, scheduler ------------------------


def test_clean_text_keeps_markdown_lines_and_recurses() -> None:
    from otakrawl.pipelines import CleanTextPipeline

    md = "# Title  \r\n\r\nSome   text\there.\n\n\n\n- one\n  - nested\t \n\n    code  block\n"

    async def go() -> list[Any]:
        return [
            await CleanTextPipeline().process_item(Item(md=md, tags=[" a  b ", {"x": "c \n\n\n\nd"}], n=1)),
            await CleanTextPipeline(fields=["a"]).process_item(Item(a=" x  y ", b=" x  y ")),
            await CleanTextPipeline(exclude=["b"]).process_item(Item(a=" x  y ", b=" x  y ")),
        ]

    everything, only, but = asyncio.run(go())
    assert everything["md"] == "# Title\n\nSome text here.\n\n- one\n  - nested\n\n    code block"
    assert everything["tags"] == ["a b", {"x": "c\n\nd"}] and everything["n"] == 1
    assert only == {"a": "x y", "b": " x  y "} and but == {"a": "x y", "b": " x  y "}


def test_dedupe_by_keys_passes_items_without_them() -> None:
    from otakrawl.pipelines import DedupePipeline

    class NoIds(Pages):
        def parse(self, response: Any) -> Any:
            yield {"title": "no id"}
            yield {"title": "no id either", "id": None}

    items, engine = run_spider(NoIds(), FakeFetcher(_page), pipelines=[DedupePipeline(keys=["id"])])
    assert len(items) == 2 and engine.stats["dedupe_missing_keys"] == 2
    standalone = DedupePipeline(keys=["id", "site"])  # no engine, no stats: logged instead
    assert asyncio.run(standalone.process_item(Item(id=1))) is not None
    assert asyncio.run(standalone.process_item(Item(id=1))) is not None


def test_workers_have_stopped_before_anything_is_closed() -> None:
    from otakrawl.downloader import BaseMiddleware

    events: list[str] = []
    stuck = asyncio.Event()

    class Records(BaseMiddleware):
        def release(self, request: Request) -> None:
            events.append("release")

        async def close(self) -> None:
            events.append("close")

    class Hangs(FakeFetcher):
        async def fetch(self, request: Any) -> Any:
            stuck.set()
            await asyncio.Event().wait()

    async def go() -> None:
        engine = Engine(Pages(), middlewares=[Records()], fetcher=FetcherRouter(http=Hangs(_page)))
        task = asyncio.create_task(engine.run())
        await stuck.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert events == ["release", "close"]


def test_meta_sets_survive_a_saved_job(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from otakrawl.core.jobstate import JobState

    meta = {"handle_statuses": frozenset({404, 410}), "pair": (1, 2), "nested": {"s": {"b", "a"}}}
    state = JobState(tmp_path, Pages())
    with caplog.at_level("WARNING"):
        lost = state.save(
            [
                Request("https://site.example/1", meta=meta),
                Request("https://site.example/x", meta={"o": object()}),
            ],
            set(),
            2,
        )
    assert lost == 1
    assert any(
        "https://site.example/x" in r.getMessage() and "meta" in r.getMessage() for r in caplog.records
    )
    saved = state.load()
    assert saved is not None and len(saved.requests) == 1
    assert saved.requests[0].meta == {
        "handle_statuses": [404, 410],
        "pair": [1, 2],
        "nested": {"s": ["a", "b"]},
    }

    # Resumed, the list still lets the 404 through to the callback.
    items, _ = run_spider(Pages(), FakeFetcher(lambda r: html_reply("gone", 404)), job_dir=tmp_path)
    assert [i["n"] for i in items] == [1]


def test_a_saved_job_with_a_vanished_callback_says_what_to_do(tmp_path: Path) -> None:
    from otakrawl.core.jobstate import JobState

    class Old(Pages):
        def parse_detail(self, response: Any) -> Any:
            yield {}

    old = Old()
    JobState(tmp_path, old).save([Request("https://site.example/1", callback=old.parse_detail)], set(), 1)
    with pytest.raises(ValueError, match=r"state\.json.*parse_detail.*delete it"):
        run_spider(Pages(), FakeFetcher(_page), job_dir=tmp_path)


def test_a_killed_crawl_resumes_from_its_last_checkpoint(tmp_path: Path) -> None:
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
        # Batches far larger than the crawl, and no timed flush: only checkpoints write.
        return [DedupePipeline(keys=["n"]), JsonLinesPipeline(out, flush_every=1000, flush_interval=3600)]

    async def killed() -> tuple[str, str]:
        engine = Engine(
            Pages(),
            concurrency=1,
            job_dir=job,
            pipelines=pipelines(),
            checkpoint_interval=0.02,
            **offline(Hangs(_page)),
        )
        task = asyncio.create_task(engine.run())
        await stuck.wait()
        await asyncio.sleep(0.15)
        assert engine.stats["checkpoints"] > 0
        # What a kill -9 now would leave on disk.
        on_disk = (job / "state.json").read_text("utf-8"), out.read_text("utf-8")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return on_disk

    state, lines = asyncio.run(killed())
    assert sorted(json.loads(line)["n"] for line in lines.splitlines()) == [0, 1, 2]
    assert "https://site.example/3" in state  # in flight when saved: not lost
    (job / "state.json").write_text(state, "utf-8")
    out.write_text(lines + '{"n": 9', "utf-8")  # and a line cut off by the kill
    run_spider(Pages(), FakeFetcher(_page), job_dir=job, pipelines=pipelines())
    written = out.read_text("utf-8").splitlines()
    assert written[3] == '{"n": 9'
    assert sorted(json.loads(line)["n"] for line in written[:3] + written[4:]) == [0, 1, 2, 3, 4, 5]


def test_json_lines_flushes_on_a_timer(tmp_path: Path) -> None:
    from otakrawl.pipelines import JsonLinesPipeline

    out = tmp_path / "out.jsonl"

    async def go() -> str:
        pipe = JsonLinesPipeline(out, flush_every=1000, flush_interval=0.02)
        await pipe.open()
        await pipe.process_item(Item(n=1))
        await asyncio.sleep(0.15)  # no other item comes
        text = out.read_text("utf-8")
        await pipe.close()
        return text

    assert asyncio.run(go()) == '{"n": 1}\n'


def test_scheduler_scales_with_many_sites() -> None:
    from otakrawl.core.scheduler import Scheduler

    sched = Scheduler()
    for i in range(3000):
        sched.enqueue(Request(f"https://s{i}.test/", priority=i % 7))
    asked = 0

    def wait_for(r: Request) -> float:
        nonlocal asked
        asked += 1
        return 0.0

    served = []
    while (request := sched.next_ready(wait_for)[0]) is not None:
        served.append(request.priority)
    assert len(served) == 3000 and served == sorted(served, reverse=True)
    assert asked == 3000  # once per request, not once per site per request


def test_scheduler_asks_a_waiting_site_again_when_told() -> None:
    from otakrawl.core.scheduler import Scheduler

    sched = Scheduler()
    for i in range(3):
        sched.enqueue(Request(f"https://a.test/{i}"))
    sched.enqueue(Request("https://b.test/1", priority=1))
    waits = {"a.test": 0.0, "b.test": 5.0}

    def wait_for(r: Request) -> float:
        return waits[r.url.split("/")[2]]

    request, _ = sched.next_ready(wait_for)
    assert request is not None and request.url == "https://a.test/0"  # b.test must wait
    waits["b.test"] = 0.0
    request, _ = sched.next_ready(wait_for)
    assert request is not None and request.url == "https://a.test/1"  # b.test is not asked yet
    sched.recheck("https://b.test/anything")  # e.g. a request to b.test just finished
    request, _ = sched.next_ready(wait_for)
    assert request is not None and request.url == "https://b.test/1"


def test_unknown_custom_settings_are_named(caplog: pytest.LogCaptureFixture) -> None:
    class Typo(Pages):
        custom_settings = {"max_pages": 1, "concurency": 2}

    with caplog.at_level("WARNING", logger="otakrawl.core.engine"):
        items, _ = run_spider(Typo(), FakeFetcher(_page))
    assert len(items) == 1  # the known one still applies
    assert any("'concurency'" in r.getMessage() for r in caplog.records)


def test_an_engine_runs_once() -> None:
    engine = Engine(Pages(), **offline(FakeFetcher(_page)))
    assert len(asyncio.run(engine.run())) == 6
    with pytest.raises(RuntimeError, match="new Engine"):
        asyncio.run(engine.run())

    async def stream_again() -> None:
        async for _ in engine.stream():
            pass

    with pytest.raises(RuntimeError, match="new Engine"):
        asyncio.run(stream_again())


def test_max_depth_none_is_unlimited() -> None:
    from otakrawl.core import Scheduler

    assert Scheduler(max_depth=None).enqueue(Request("https://site.example/", depth=10**6))
    assert not Scheduler(max_depth=3).enqueue(Request("https://site.example/", depth=4))


def test_a_failing_errback_is_one_error() -> None:
    def refuse(request: Any) -> Any:
        raise httpx.ConnectError("refused")

    class Failing(Spider):
        name = "failing"

        def start_requests(self) -> Any:
            yield Request("https://site.example/x", errback=self.failed)

        def failed(self, failure: Any) -> None:
            raise RuntimeError("errback bug")

    _, engine = run_spider(Failing(), FakeFetcher(refuse))
    assert engine.stats["errors"] == 1


def test_malformed_links_are_refused_not_fatal() -> None:
    from otakrawl.core import Response

    page = Request("https://site.example/")
    with pytest.raises(ValueError, match=r"http://\[oops/"):
        page.follow("http://[oops/")
    response = Response(page.url, 200, {"Content-Type": "text/html"}, b"<p>hi</p>", page)
    with pytest.raises(ValueError, match=r"\[oops"):
        response.follow("http://[oops/")

    class Sloppy(Spider):
        start_urls = ["https://site.example/0"]

        def parse(self, response: Any) -> Any:
            yield Request("http://[oops/")  # built by hand, never followed
            yield {"ok": True}
            yield Request("https://site.example:bad/")

    items, engine = run_spider(Sloppy(), FakeFetcher(_page))
    assert items == [{"ok": True}]
    assert engine.stats["invalid_urls"] == 2 and engine.stats["errors"] == 0
