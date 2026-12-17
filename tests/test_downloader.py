"""Fetchers and downloader middlewares."""

from __future__ import annotations

import asyncio
import importlib.util
import random
from typing import Any

import httpx
import pytest

from otakrawl.core import Request, Response, Spider
from otakrawl.downloader import (
    AutoThrottleMiddleware,
    DefaultHeadersMiddleware,
    FetcherRouter,
    HttpFetcher,
    RedirectMiddleware,
    RetryMiddleware,
    RobotsTxtMiddleware,
)
from otakrawl.downloader.middlewares import DEFAULT_USER_AGENT, robots
from otakrawl.exceptions import ResponseSkipped

from .conftest import FakeFetcher, run_spider


class OneUrl(Spider):
    start_urls = ["https://site.example/"]


def test_throttle_jitter_never_undercuts_site_delays() -> None:
    async def smallest_gap() -> float:
        random.seed(1)
        mw = AutoThrottleMiddleware(start_delay=1.0, site_delays={"api.jikan.moe": 1.2})
        mw._delay["api.jikan.moe"] = 1.0  # adapted below the published limit
        loop = asyncio.get_running_loop()
        gaps = []
        for _ in range(200):
            mw._next_time.pop("api.jikan.moe", None)
            before = loop.time()
            await mw.process_request(Request("https://api.jikan.moe/v4/anime/1"))
            gaps.append(mw._next_time["api.jikan.moe"] - before)
        return min(gaps)

    assert asyncio.run(smallest_gap()) >= 1.2 - 1e-6


ROBOTS = """User-agent: *
Content-Signal: ai-train=no, search=yes
Disallow: /private

User-agent: MyBot
Content-Signal: ai-train=yes
Disallow:
"""


def test_content_signals_follow_the_matching_group() -> None:
    _, own = RobotsTxtMiddleware.normalize(ROBOTS, "MyBot/1.0 (+https://me.example)")
    _, other = RobotsTxtMiddleware.normalize(ROBOTS, "OtherBot")
    assert own == {"ai-train": "yes"}
    assert other == {"ai-train": "no", "search": "yes"}


def _escalations(content_type: str, status: int = 403, body: str = "x" * 5000) -> int:
    browser = FakeFetcher(lambda r: (200, "text/html", "<p>rendered</p>"))
    blocked = FakeFetcher(lambda r: (status, content_type, body))
    asyncio.run(FetcherRouter(http=blocked, browser=browser).fetch(Request("https://api.example/x")))
    return len(browser.requests)


def test_json_errors_are_not_sent_to_the_browser() -> None:
    assert _escalations("application/json") == 0
    assert _escalations("application/json", 503) == 0


def test_blocked_html_is_escalated() -> None:
    assert _escalations("text/html; charset=utf-8") == 1


def test_an_overloaded_server_is_not_escalated_but_a_challenge_is() -> None:
    # A plain 503 is a busy server: Retry tries again later, a browser would only add load.
    assert _escalations("text/html", 503) == 0
    challenge = "<title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/x.js'></script>"
    assert _escalations("text/html", 503, challenge) == 1


@pytest.mark.parametrize("status", [301, 302, 307, 404])
def test_redirects_and_error_pages_with_scripts_are_not_escalated(status: int) -> None:
    # Chromium would follow the redirect itself, past robots.txt and allowed_domains.
    assert _escalations("text/html", status, "<script>location='https://elsewhere.example/'</script>") == 0
    assert _escalations("text/html", 200, "<script>render()</script>") == 1  # an empty JS shell


class FailingBrowser(FakeFetcher):
    async def fetch(self, request: Request) -> Response:
        self.requests.append(request)
        raise RuntimeError("the browser was blocked too")


@pytest.mark.parametrize("browser_fails", ["raises", "blocked"])
def test_an_origin_the_browser_cannot_pass_stops_being_escalated(browser_fails: str) -> None:
    blocked = FakeFetcher(lambda r: (403, "text/html", "x" * 5000))
    browser = (
        FailingBrowser(lambda r: (200, "text/html", ""))
        if browser_fails == "raises"
        else FakeFetcher(lambda r: (403, "text/html", "x" * 5000))
    )
    router = FetcherRouter(http=blocked, browser=browser, max_failed_escalations=2)

    async def go(*urls: str) -> None:
        for url in urls:
            await router.fetch(Request(url))

    asyncio.run(go(*(f"https://wall.example/{i}" for i in range(5))))
    assert len(browser.requests) == 2  # then the HTTP answer is kept, without a render
    assert len(blocked.requests) == 5
    assert not router.escalates_to("https://wall.example/next")
    assert router.escalates_to("https://other.example/")  # counted per origin
    asyncio.run(go("https://other.example/"))
    assert len(browser.requests) == 3


def test_a_successful_escalation_resets_the_count() -> None:
    outcomes = iter([RuntimeError("flaky"), None, RuntimeError("flaky"), RuntimeError("flaky")])

    class Flaky(FakeFetcher):
        async def fetch(self, request: Request) -> Response:
            error = next(outcomes)
            if error is not None:
                raise error
            return await super().fetch(request)

    blocked = FakeFetcher(lambda r: (403, "text/html", "x" * 5000))
    browser = Flaky(lambda r: (200, "text/html", "<p>rendered</p>" * 300))
    router = FetcherRouter(http=blocked, browser=browser, max_failed_escalations=2)

    async def go() -> list[Response]:
        return [await router.fetch(Request(f"https://site.example/{i}")) for i in range(4)]

    responses = asyncio.run(go())
    assert [r.status for r in responses] == [403, 200, 403, 403]
    assert not router.escalates_to("https://site.example/")  # two failures after the success
    assert FetcherRouter(http=blocked, browser=browser, max_failed_escalations=None).escalates_to(
        "https://a.example/"
    )
    with pytest.raises(ValueError):
        FetcherRouter(http=blocked, max_failed_escalations=0)


def test_response_headers_are_case_insensitive() -> None:
    r = Response("u", 200, {"content-TYPE": "Application/JSON; charset=utf-8"}, b"{}", Request("u"))
    assert r.header("Content-Type") is not None
    assert r.mime_type == "application/json"


def test_default_user_agent_is_honest_and_rotation_is_opt_in() -> None:
    async def agent(mw: DefaultHeadersMiddleware) -> str:
        request = Request("https://site.example/")
        await mw.process_request(request)
        return request.headers["User-Agent"]

    assert asyncio.run(agent(DefaultHeadersMiddleware())) == DEFAULT_USER_AGENT
    assert asyncio.run(agent(DefaultHeadersMiddleware(rotate=True))) in DefaultHeadersMiddleware.USER_AGENTS
    assert asyncio.run(agent(DefaultHeadersMiddleware("Me/1.0", rotate=True))) == "Me/1.0"


def test_engine_obeys_robots_rules_for_its_own_name() -> None:
    from otakrawl.core import Engine, Spider

    agent = Engine(Spider()).middlewares[0]
    assert isinstance(agent, RobotsTxtMiddleware)
    assert agent.agent == DEFAULT_USER_AGENT
    _, signals = RobotsTxtMiddleware.normalize(
        "User-agent: otakrawl\nContent-Signal: ai-train=no\n", agent.agent
    )
    assert signals == {"ai-train": "no"}


# --- robots.txt availability (RFC 9309) ---------------------------------------------------


def _robots(monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[httpx.Request]:
    """Serve robots.txt with ``answer(request)``; returns the requests made."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        result: httpx.Response = answer(request)
        return result

    real = httpx.AsyncClient
    monkeypatch.setattr(
        robots.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    return seen


def _ask(mw: RobotsTxtMiddleware, *urls: str) -> list[Response | None]:
    async def go() -> list[Response | None]:
        try:
            return [await mw.process_request(Request(u)) for u in urls]
        finally:
            await mw.close()

    return asyncio.run(go())


@pytest.mark.parametrize("status", [500, 503, 429])
def test_robots_server_errors_disallow_everything(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    _robots(monkeypatch, lambda r: httpx.Response(status))
    [blocked] = _ask(RobotsTxtMiddleware(robots_retries=0), "https://site.example/page")
    assert blocked is not None and blocked.status == 403
    assert blocked.request.meta["robots_unreachable"] is True


def test_robots_network_error_disallows_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    _robots(monkeypatch, refuse)
    [blocked] = _ask(RobotsTxtMiddleware(robots_retries=0), "https://site.example/page")
    assert blocked is not None and blocked.request.meta["robots_unreachable"] is True


@pytest.mark.parametrize("status", [401, 403, 404, 410])
def test_robots_client_errors_allow_everything(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    _robots(monkeypatch, lambda r: httpx.Response(status))
    assert _ask(RobotsTxtMiddleware(), "https://site.example/page") == [None]


def test_unreachable_robots_is_asked_again_later(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([httpx.Response(503), httpx.Response(200, text="User-agent: *\nDisallow:\n")])
    seen = _robots(monkeypatch, lambda r: next(answers))
    mw = RobotsTxtMiddleware(unreachable_retry=0, robots_retries=0)
    first, second = _ask(mw, "https://site.example/a", "https://site.example/b")
    assert first is not None and second is None
    assert len(seen) == 2


def test_robots_is_fetched_once_with_a_real_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _robots(monkeypatch, lambda r: httpx.Response(200, text="User-agent: *\nDisallow: /x\n"))
    results = _ask(
        RobotsTxtMiddleware(), "https://site.example/a", "https://site.example/x", "https://site.example/b"
    )
    assert [r is None for r in results] == [True, False, True]
    assert len(seen) == 1
    assert seen[0].headers["user-agent"] == DEFAULT_USER_AGENT


def test_robots_crawl_delay_reaches_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    rules = "User-agent: *\nCrawl-delay: 5\nRequest-rate: 1/8\n\nUser-agent: fastbot\nDisallow:\n"
    _robots(monkeypatch, lambda r: httpx.Response(200, text=rules))
    requests = [Request("https://slow.example/a"), Request("https://slow.example/b")]

    async def go() -> None:
        for mw, request in zip(
            (RobotsTxtMiddleware(), RobotsTxtMiddleware("fastbot")), requests, strict=True
        ):
            try:
                assert await mw.process_request(request) is None
            finally:
                await mw.close()

    asyncio.run(go())
    assert requests[0].meta["crawl_delay"] == 8.0  # the larger of 5 s and 1 request per 8 s
    assert requests[1].meta["crawl_delay"] is None  # its own group asks for no delay


def test_throttle_never_goes_faster_than_robots_crawl_delay() -> None:
    mw = AutoThrottleMiddleware(start_delay=0.1, min_delay=0.1, max_delay=1.0)

    async def go() -> tuple[float, float, float]:
        request = Request("https://slow.example/a", meta={"crawl_delay": 5.0})
        await mw.process_request(request)
        slot = mw.next_slot_in("https://slow.example/b")
        # Fast answers and 429s move the adaptive delay, never below the floor.
        fast = Response("https://slow.example/a", 200, {}, b"", request, elapsed=0.01)
        await mw.process_response(request, fast)
        after_fast = mw.delay_for("https://slow.example/b")
        # robots.txt read again without a Crawl-delay: the floor goes.
        await mw.process_request(Request("https://slow.example/c", meta={"crawl_delay": None}))
        return slot, after_fast, mw.floor_for("https://slow.example/d")

    slot, after_fast, lifted = asyncio.run(go())
    assert slot >= 5.0 - 0.1  # the jitter never undercuts the site's delay
    assert after_fast == 5.0
    assert lifted == 0.0
    assert mw.delay_for("https://other.example/") == 0.1  # other hosts are not slowed


def test_engine_spaces_requests_by_crawl_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    _robots(monkeypatch, lambda r: httpx.Response(200, text="User-agent: *\nCrawl-delay: 1\n"))
    times: list[float] = []

    def stamp(request: Request) -> Any:
        times.append(asyncio.get_running_loop().time())
        return 200, "application/json", {}

    class Two(Spider):
        start_urls = ["https://slow.example/1", "https://slow.example/2"]

    from otakrawl.core import Engine
    from otakrawl.downloader import FetcherRouter

    engine = Engine(Two(), concurrency=2, fetcher=FetcherRouter(FakeFetcher(stamp), auto_escalate=False))
    throttle = engine.middlewares[-1]
    assert isinstance(throttle, AutoThrottleMiddleware)
    throttle.start_delay = throttle.min_delay = 0.0
    asyncio.run(engine.run())
    assert len(times) == 2 and times[1] - times[0] >= 1.0 * 0.99


def test_robots_txt_is_read_again_after_max_age(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(
        [
            httpx.Response(200, text="User-agent: *\nDisallow:\n"),
            httpx.Response(200, text="User-agent: *\nDisallow: /\n"),
        ]
    )
    seen = _robots(monkeypatch, lambda r: next(answers))
    first, second = _ask(RobotsTxtMiddleware(max_age=0), "https://site.example/a", "https://site.example/b")
    assert first is None and second is not None  # the site changed its rules meanwhile
    assert second.request.meta.get("robots_unreachable") is None
    assert len(seen) == 2


def test_retry_backoff_grows_and_is_capped() -> None:
    mw = RetryMiddleware(max_retries=10, backoff=1.0, max_backoff=4.0)
    request = Request("https://site.example/")
    delays = []
    for _ in range(4):
        retry = mw._retry(request)
        assert retry is not None
        delays.append(retry.meta["retry_delay"])
        request = retry
    assert 0.75 <= delays[0] <= 1.25 and 1.5 <= delays[1] <= 2.5
    assert all(d <= 4.0 * 1.25 for d in delays)


# --- HttpFetcher limits -------------------------------------------------------------------


def _fetch(fetcher: HttpFetcher, response: httpx.Response) -> Response:
    async def go() -> Response:
        fetcher.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response))
        try:
            return await fetcher.fetch(Request("https://site.example/file"))
        finally:
            await fetcher.close()

    return asyncio.run(go())


def test_fetcher_skips_binary_types() -> None:
    zipped = httpx.Response(200, headers={"Content-Type": "application/zip"}, content=b"PK")
    with pytest.raises(ResponseSkipped) as exc:
        _fetch(HttpFetcher(), zipped)
    assert exc.value.reason == "content_type"
    assert _fetch(HttpFetcher(allowed_types=None), zipped).body == b"PK"


def test_fetcher_refuses_oversized_bodies() -> None:
    declared = httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"x" * 100)
    with pytest.raises(ResponseSkipped, match="100 bytes"):
        _fetch(HttpFetcher(max_body_size=10), declared)

    async def chunks() -> Any:
        for _ in range(10):
            yield b"x" * 10

    undeclared = httpx.Response(200, headers={"Content-Type": "text/html"}, content=chunks())
    with pytest.raises(ResponseSkipped) as exc:
        _fetch(HttpFetcher(max_body_size=50), undeclared)
    assert exc.value.reason == "too_large"


def test_skipped_responses_are_counted_not_errors() -> None:
    class Skips(FakeFetcher):
        async def fetch(self, request: Request) -> Response:
            raise ResponseSkipped(request.url, "too_large")

    _, engine = run_spider(OneUrl(), Skips(lambda r: (200, "text/html", "")))
    assert engine.stats["skipped_too_large"] == 1
    assert engine.stats["errors"] == 0


@pytest.mark.skipif(importlib.util.find_spec("h2") is not None, reason="h2 is installed")
def test_http2_without_h2_explains_the_extra() -> None:
    with pytest.raises(ImportError, match=r"otakrawl\[http2\]"):
        HttpFetcher(http2=True)


# --- AutoThrottle: Retry-After, backing off, adapting ---------------------------------------


def test_retry_after_reads_seconds_and_dates() -> None:
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    from otakrawl.downloader.middlewares.throttle import retry_after_seconds

    assert retry_after_seconds({"Retry-After": "120"}) == 120.0
    assert retry_after_seconds({"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"}) == 0.0  # past
    soon = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=60), usegmt=True)
    assert 50 < (retry_after_seconds({"Retry-After": soon}) or 0) <= 60
    assert retry_after_seconds({"Retry-After": "soon"}) is None
    assert retry_after_seconds({}) is None


def test_429_doubles_the_delay_and_retry_after_holds_the_host() -> None:
    async def go() -> tuple[float, float, float]:
        mw = AutoThrottleMiddleware(start_delay=1.0, max_delay=3.0)
        req = Request("https://a.test/")
        await mw.process_response(req, Response(req.url, 429, {}, b"", req))
        first = mw.delay_for(req.url)
        await mw.process_response(req, Response(req.url, 503, {"Retry-After": "10"}, b"", req))
        return first, mw.delay_for(req.url), mw.next_slot_in(req.url)

    first, second, wait = asyncio.run(go())
    assert (first, second) == (2.0, 3.0)  # doubled, then capped at max_delay
    assert wait > 9


def test_only_a_success_lowers_the_delay() -> None:
    async def go() -> tuple[float, float, float]:
        mw = AutoThrottleMiddleware(start_delay=2.0, min_delay=0.25)
        req = Request("https://a.test/")
        await mw.process_response(req, Response(req.url, 404, {}, b"", req, elapsed=0.1))
        after_404 = mw.delay_for(req.url)
        await mw.process_response(req, Response(req.url, 200, {}, b"", req, elapsed=0.1))
        after_200 = mw.delay_for(req.url)
        await mw.process_response(req, Response(req.url, 500, {}, b"", req, elapsed=9.0))
        return after_404, after_200, mw.delay_for(req.url)

    after_404, after_200, after_slow_500 = asyncio.run(go())
    assert after_404 == 2.0  # a fast error says nothing about the server's load
    assert after_200 == pytest.approx(1.05)  # halfway toward the latency
    assert after_slow_500 > after_200  # a slow answer may raise it, whatever its status


def test_throttle_tells_the_engine_how_long_to_wait() -> None:
    async def go() -> tuple[float, float, float]:
        mw = AutoThrottleMiddleware(start_delay=1.0)
        a, b = Request("https://a.test/1"), Request("https://a.test/2")
        fresh = mw.ready_in(a)
        mw.claim(a)
        behind_claim = mw.ready_in(b)  # a is about to take the next slot
        await mw.process_request(a)
        mw.release(a)
        return fresh, behind_claim, mw.ready_in(b)

    fresh, behind_claim, after = asyncio.run(go())
    assert fresh <= 0 and behind_claim >= 1.0 and 0.5 < after <= 1.2


# --- BrowserFetcher, with Playwright faked --------------------------------------------------


class FakePage:
    def __init__(self) -> None:
        self.url = ""
        self.routes: list[str] = []
        self.handler: Any = None
        self.closed = False

    async def route(self, pattern: str, handler: Any) -> None:
        self.routes.append(pattern)
        self.handler = handler

    async def goto(self, url: str, wait_until: str) -> Any:
        self.url = url + "#rendered"

        class Reply:
            status = 201
            headers = {"Content-Type": "text/html; charset=shift_jis", "x-served-by": "edge"}

        return Reply()

    async def wait_for_load_state(self, state: str, timeout: int) -> None:
        raise TimeoutError("still busy")  # live pages never go idle: the fetcher carries on

    async def wait_for_selector(self, selector: str, timeout: int) -> None:
        pass

    async def content(self) -> str:
        return "<html><body><p>ナルト</p></body></html>"

    async def close(self) -> None:
        self.closed = True


def browser_with(page: FakePage, **kwargs: Any) -> Any:
    from otakrawl.downloader import BrowserFetcher

    class Closable:
        def __init__(self) -> None:
            self.closed = False
            self.connected = True

        def is_connected(self) -> bool:
            return self.connected

        async def new_page(self) -> FakePage:
            return page

        async def close(self) -> None:
            self.closed = True

        async def stop(self) -> None:
            self.closed = True

    fetcher = BrowserFetcher(**kwargs)
    fetcher._context, fetcher._browser, fetcher._pw = Closable(), Closable(), Closable()
    return fetcher


def test_browser_fetcher_renders_a_page() -> None:
    page = FakePage()
    fetcher = browser_with(page, wait_selector="p")

    async def go() -> Response:
        response = await fetcher.fetch(Request("https://site.example/", headers={"X-Test": "1"}))
        await fetcher.close()
        return response

    response = asyncio.run(go())
    assert response.status == 201 and response.url == "https://site.example/#rendered"
    assert response.header("content-type") == "text/html; charset=utf-8"  # the DOM, re-encoded
    assert response.header("x-served-by") == "edge"
    assert "ナルト" in response.text
    assert page.routes == ["**/*"] and page.closed
    assert fetcher._context is None and fetcher._pw is None


class FakeRoute:
    """A request of the page, as Playwright's route handler sees it."""

    def __init__(self, url: str, resource_type: str = "script") -> None:
        class Sub:
            pass

        self.request = Sub()
        self.request.url = url  # type: ignore[attr-defined]
        self.request.resource_type = resource_type  # type: ignore[attr-defined]
        self.request.headers = {"user-agent": "Chromium", "accept": "*/*"}  # type: ignore[attr-defined]
        self.outcome: Any = None

    async def abort(self) -> None:
        self.outcome = "aborted"

    async def continue_(self, headers: dict[str, str] | None = None) -> None:
        self.outcome = headers


def test_browser_sends_request_headers_only_to_their_own_origin() -> None:
    page = FakePage()
    fetcher = browser_with(page)
    secret = {"Authorization": "Bearer t", "User-Agent": "Me/1.0"}
    asyncio.run(fetcher.fetch(Request("https://site.example/page", headers=secret)))
    routes = {
        "own": FakeRoute("https://site.example/page", "document"),
        "own_api": FakeRoute("https://site.example/api/x", "fetch"),
        "tracker": FakeRoute("https://tracker.example/t.js"),
        "other_port": FakeRoute("https://site.example:8443/x"),
        "image": FakeRoute("https://site.example/logo.png", "image"),
    }

    async def route_all() -> None:
        for route in routes.values():
            await page.handler(route)

    asyncio.run(route_all())
    expected = {"user-agent": "Me/1.0", "accept": "*/*", "authorization": "Bearer t"}
    assert routes["own"].outcome == expected and routes["own_api"].outcome == expected
    assert routes["tracker"].outcome is None and routes["other_port"].outcome is None  # unchanged
    assert routes["image"].outcome == "aborted"


def test_browser_caps_the_pages_open_at_once() -> None:
    peak = {"now": 0, "max": 0}

    class Slow(FakePage):
        async def goto(self, url: str, wait_until: str) -> Any:
            peak["now"] += 1
            peak["max"] = max(peak["max"], peak["now"])
            await asyncio.sleep(0.01)
            peak["now"] -= 1
            return await super().goto(url, wait_until)

    fetcher = browser_with(Slow(), max_open_pages=2)

    async def go() -> None:
        await asyncio.gather(*(fetcher.fetch(Request(f"https://site.example/{i}")) for i in range(6)))

    asyncio.run(go())
    assert peak["max"] == 2
    with pytest.raises(ValueError):
        browser_with(FakePage(), max_open_pages=0)


class PlaywrightError(Exception):
    """Stands in for playwright's own errors, recognised by their module."""


PlaywrightError.__module__ = "playwright._impl._errors"


class PlaywrightTimeout(PlaywrightError):
    pass


PlaywrightTimeout.__name__ = "TimeoutError"
PlaywrightTimeout.__module__ = PlaywrightError.__module__


@pytest.mark.parametrize(
    ("error", "transient"),
    [
        (PlaywrightTimeout("Timeout 30000ms exceeded"), True),
        (PlaywrightError("page.goto: net::ERR_CONNECTION_RESET at https://x"), True),
        (PlaywrightError("page.goto: net::ERR_ABORTED at https://x"), False),
        (PlaywrightError("Target page, context or browser has been closed"), False),
        (KeyError("a bug of ours"), False),
    ],
)
def test_browser_timeouts_and_network_errors_are_retried(error: Exception, transient: bool) -> None:
    from otakrawl.exceptions import TransientFetchError

    class Failing(FakePage):
        async def goto(self, url: str, wait_until: str) -> Any:
            raise error

    page = Failing()
    with pytest.raises(Exception) as caught:
        asyncio.run(browser_with(page).fetch(Request("https://site.example/")))
    assert page.closed
    assert isinstance(caught.value, TransientFetchError) is transient
    if transient:
        assert caught.value.__cause__ is error
        retry = asyncio.run(
            RetryMiddleware().process_exception(Request("https://site.example/"), caught.value)
        )
        assert retry is not None and retry.meta["retry_times"] == 1
    else:
        assert caught.value is error


def test_a_missing_wait_selector_is_not_retried() -> None:
    from otakrawl.exceptions import SelectorNotFound

    class NoSuchElement(FakePage):
        async def wait_for_selector(self, selector: str, timeout: int) -> None:
            self.waited = timeout
            raise PlaywrightTimeout(f"Timeout {timeout}ms exceeded")

    page = NoSuchElement()
    fetcher = browser_with(page, wait_selector=".chapter", selector_timeout_ms=500)
    with pytest.raises(SelectorNotFound) as caught:
        asyncio.run(fetcher.fetch(Request("https://site.example/")))
    assert caught.value.selector == ".chapter" and isinstance(caught.value.__cause__, PlaywrightTimeout)
    assert page.waited == 500 and page.closed
    assert (
        asyncio.run(RetryMiddleware().process_exception(Request("https://site.example/"), caught.value))
        is None
    )


def test_a_crash_while_rendering_is_retried() -> None:
    from otakrawl.exceptions import TransientFetchError

    page = FakePage()
    fetcher = browser_with(page)

    class Crashing(FakePage):
        async def goto(self, url: str, wait_until: str) -> Any:
            fetcher._browser.connected = False
            raise PlaywrightError("Target page, context or browser has been closed")

        async def close(self) -> None:
            raise PlaywrightError("Target closed")  # the page went with the browser

    fetcher._context.new_page = lambda: _ready(Crashing())
    with pytest.raises(TransientFetchError, match="disconnected"):
        asyncio.run(fetcher.fetch(Request("https://site.example/")))


async def _ready(value: Any) -> Any:
    return value


def test_a_disconnected_browser_is_relaunched() -> None:
    page = FakePage()
    fetcher = browser_with(page)
    dead_browser, dead_context = fetcher._browser, fetcher._context
    dead_browser.connected = False
    launches = []

    async def start() -> None:
        launches.append(1)
        fresh = browser_with(page)
        fetcher._pw, fetcher._browser, fetcher._context = fresh._pw, fresh._browser, fresh._context

    fetcher._start = start
    response = asyncio.run(fetcher.fetch(Request("https://site.example/")))
    assert response.status == 201 and launches == [1]
    assert dead_browser.closed and dead_context.closed  # the old process is let go
    asyncio.run(fetcher.fetch(Request("https://site.example/2")))
    assert launches == [1]  # a live browser is kept


def test_browser_fetcher_refuses_post_and_reports_close_errors() -> None:
    fetcher = browser_with(FakePage())
    with pytest.raises(ValueError, match="only supports GET"):
        asyncio.run(fetcher.fetch(Request("https://site.example/", method="POST")))

    class Broken:
        async def close(self) -> None:
            raise RuntimeError("gone")

    fetcher._context = Broken()
    with pytest.raises(RuntimeError, match="gone"):
        asyncio.run(fetcher.close())
    assert fetcher._browser is None  # every part was still let go


def test_browser_fetcher_without_playwright(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from otakrawl.downloader import BrowserFetcher

    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    with pytest.raises(ImportError, match="otakrawl\\[browser\\]"):
        asyncio.run(BrowserFetcher().fetch(Request("https://site.example/")))


# --- redirects ---------------------------------------------------------------------------


def _redirect(
    status: int, location: str, request: Request | None = None, mw: RedirectMiddleware | None = None
) -> Response | Request:
    request = request or Request("https://site.example/old")
    response = Response(request.url, status, {"Location": location}, b"", request)
    return asyncio.run((mw or RedirectMiddleware()).process_response(request, response))


def test_a_redirect_is_a_new_request_with_its_history() -> None:
    def parse(response: Response) -> None:
        pass

    start = Request("https://site.example/old", callback=parse, depth=2, priority=5, meta={"page": 1})
    hop = _redirect(301, "/new", start)
    assert isinstance(hop, Request)
    assert hop.url == "https://site.example/new"
    assert (hop.callback, hop.depth, hop.priority) == (parse, 2, 5)
    assert hop.meta == {"page": 1, "redirect_times": 1, "redirect_urls": ["https://site.example/old"]}
    again = _redirect(302, "https://site.example/newest", hop)
    assert isinstance(again, Request)
    assert again.meta["redirect_urls"] == ["https://site.example/old", "https://site.example/new"]
    assert start.meta == {"page": 1}  # the original request is left as it was


def test_a_redirect_changes_the_method_as_browsers_do() -> None:
    post = Request.post_json("https://site.example/form", {"q": 1})
    for status, method in ((301, "GET"), (302, "GET"), (303, "GET"), (307, "POST"), (308, "POST")):
        hop = _redirect(status, "/done", post)
        assert isinstance(hop, Request)
        assert hop.method == method, status
        assert (hop.body is None) == (method == "GET")
        assert ("Content-Type" in hop.headers) == (method == "POST")


def test_credentials_stay_with_their_origin() -> None:
    secret = Request("https://site.example/a", headers={"Authorization": "x", "cookie": "y", "Accept": "*/*"})
    same = _redirect(302, "/b", secret)
    other = _redirect(302, "https://cdn.example/b", secret)
    assert isinstance(same, Request) and isinstance(other, Request)
    assert same.headers == secret.headers
    assert other.headers == {"Accept": "*/*"}


def test_a_retried_request_redirects_like_a_new_one() -> None:
    retried = Request(
        "https://site.example/a", dont_filter=True, meta={"retry_times": 1, "cached": True, "keep": 1}
    )
    hop = _redirect(301, "/b", retried)
    assert isinstance(hop, Request)
    assert hop.meta == {"keep": 1, "redirect_times": 1, "redirect_urls": ["https://site.example/a"]}
    assert not hop.dont_filter  # the new URL must pass the duplicate filter
    kept = _redirect(301, "/b", Request("https://site.example/a", dont_filter=True))
    assert isinstance(kept, Request) and kept.dont_filter  # the spider's own choice is kept


def test_what_is_not_redirected_goes_to_the_callback() -> None:
    assert isinstance(_redirect(304, "/b"), Response)
    assert isinstance(_redirect(302, ""), Response)
    assert isinstance(_redirect(302, "ftp://site.example/b"), Response)
    assert isinstance(
        _redirect(302, "/b", Request("https://site.example/a", meta={"dont_redirect": True})), Response
    )


def test_too_many_redirects_are_skipped() -> None:
    deep = Request("https://site.example/a", meta={"redirect_times": 3})
    with pytest.raises(ResponseSkipped) as exc:
        _redirect(302, "/b", deep, RedirectMiddleware(max_redirects=3))
    assert exc.value.reason == "too_many_redirects"


def _serve(monkeypatch: pytest.MonkeyPatch, pages: dict[str, httpx.Response]) -> list[str]:
    """Answer every httpx request in the process from ``pages``; returns the URLs asked for."""
    asked: list[str] = []

    async def handle(self: Any, request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return pages.get(str(request.url), httpx.Response(404))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return asked


def _moved(location: str, status: int = 302) -> httpx.Response:
    return httpx.Response(status, headers={"Location": location})


def _html(body: str) -> httpx.Response:
    return httpx.Response(200, headers={"Content-Type": "text/html"}, text=body)


def test_the_fetcher_leaves_redirects_to_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(
        monkeypatch,
        {"https://site.example/old": _moved("/new", 301), "https://site.example/new": _html("hi")},
    )

    async def fetch(fetcher: HttpFetcher) -> Response:
        try:
            return await fetcher.fetch(Request("https://site.example/old"))
        finally:
            await fetcher.close()

    assert asyncio.run(fetch(HttpFetcher())).status == 301
    followed = asyncio.run(fetch(HttpFetcher(follow_redirects=True)))
    assert (followed.status, followed.url) == (200, "https://site.example/new")


def test_every_redirect_hop_is_checked_like_a_link(monkeypatch: pytest.MonkeyPatch) -> None:
    from otakrawl.core import Engine

    links = ["/old", "/moved-off", "/moved-private", "/loop-a"]
    asked = _serve(
        monkeypatch,
        {
            "https://site.example/robots.txt": httpx.Response(
                200, text="User-agent: *\nDisallow: /private\n"
            ),
            "https://site.example/": _html("".join(f'<a href="{u}">x</a>' for u in links)),
            "https://site.example/old": _moved("/new", 301),
            "https://site.example/new": _html("new"),
            "https://site.example/moved-off": _moved("https://elsewhere.example/x"),
            "https://site.example/moved-private": _moved("/private/x"),
            "https://site.example/loop-a": _moved("/loop-b"),
            "https://site.example/loop-b": _moved("/loop-a"),
        },
    )

    class Site(Spider):
        start_urls = ["https://site.example/"]
        allowed_domains = ["site.example"]

        def parse(self, response: Response) -> Any:
            yield {"url": response.url, "via": response.request.meta.get("redirect_urls")}
            if response.url == self.start_urls[0]:
                for href in response.selector.links():
                    yield response.follow(href)

    engine = Engine(Site(), max_pages=5, progress_interval=None)  # the default middleware stack
    for mw in engine.middlewares:
        if isinstance(mw, AutoThrottleMiddleware):
            mw.start_delay = mw.min_delay = 0.0
    items = asyncio.run(engine.run())

    assert sorted((i["url"], i["via"]) for i in items) == [
        ("https://site.example/", None),
        ("https://site.example/new", ["https://site.example/old"]),
    ]
    assert not [u for u in asked if "elsewhere" in u or "/private" in u]
    assert asked.count("https://site.example/loop-a") == 1
    assert engine.stats["redirects"] == 3  # old -> new, moved-private -> private/x, loop-a -> loop-b
    assert engine.stats["redirects_dropped"] == 2  # off-site, and the way back to loop-a
    assert engine.stats["robots_blocked"] == 1


# --- robots.txt: passing failures, wildcards, size, memory ---------------------------------


def test_robots_failure_holds_requests_back_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    answers: Any = iter(
        [
            httpx.Response(503),
            httpx.ReadTimeout("slow"),
            httpx.Response(200, text="User-agent: *\nDisallow: /x\n"),
        ]
    )

    def answer(request: httpx.Request) -> httpx.Response:
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    seen = _robots(monkeypatch, answer)
    mw = RobotsTxtMiddleware(robots_retry_delay=0.05)

    async def go() -> tuple[list[Response | None], float, float]:
        try:
            first = asyncio.create_task(mw.process_request(Request("https://site.example/a")))
            await asyncio.sleep(0.01)  # robots.txt failed once: the site's requests wait
            held, other = (
                mw.ready_in(Request("https://site.example/b")),
                mw.ready_in(Request("https://else.example/")),
            )
            results = [await first, await mw.process_request(Request("https://site.example/x"))]
            return results, held, other
        finally:
            await mw.close()

    (first, blocked), held, other = asyncio.run(go())
    assert held > 0 and other == 0.0  # the engine serves other sites meanwhile
    assert first is None  # not a fake 403: the page is fetched once robots.txt could be read
    assert blocked is not None and not blocked.request.meta.get("robots_unreachable")
    assert len(seen) == 3


def test_robots_failure_gives_up_after_its_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _robots(monkeypatch, lambda r: httpx.Response(500))
    [blocked] = _ask(
        RobotsTxtMiddleware(robots_retries=2, robots_retry_delay=0.001), "https://site.example/a"
    )
    assert blocked is not None and blocked.request.meta["robots_unreachable"] is True
    assert len(seen) == 3  # the first try and two retries, then RFC 9309: disallow all


def test_robots_keeps_rules_it_read_while_a_refresh_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([httpx.Response(200, text="User-agent: *\nDisallow: /x\n"), httpx.Response(503)])
    _robots(monkeypatch, lambda r: next(answers))
    mw = RobotsTxtMiddleware(max_age=0, robots_retry_delay=60)
    a, x = _ask(mw, "https://site.example/a", "https://site.example/x")
    assert a is None and x is not None and not x.request.meta.get("robots_unreachable")


ROBOTS_WILDCARDS = """User-agent: *
Disallow: /*.php$
Disallow: /search*q=
Disallow: /private/
Allow: /private/public
Disallow: /fish
Allow: /fish*.html
Allow: /page
Disallow: /*.gif$
"""


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/index.php", False),
        ("/index.php?x=1", True),  # "$": the URL ends there
        ("/a/b.php", False),
        ("/search?q=naruto", False),
        ("/search/all?lang=en&q=x", False),
        ("/search?lang=en", True),
        ("/private/x", False),
        ("/private/public/y", True),  # longest match wins, whatever the order
        ("/fish/salmon.html", True),
        ("/fish/salmon.htm", False),
        ("/page", True),
        ("/robots.txt", True),
        ("/%7Eme", True),
        ("/caf%C3%A9.gif", False),  # escaped and unescaped paths compare equal
        ("/café.gif", False),
    ],
)
def test_robots_wildcards_and_longest_match(path: str, allowed: bool) -> None:
    from otakrawl.downloader.middlewares.robots import RobotRules

    rules = RobotRules.parse(ROBOTS_WILDCARDS)
    assert rules.can_fetch("otakrawl", "https://site.example" + path) is allowed


def test_robots_rules_pick_the_agents_group_and_ignore_empty_rules() -> None:
    from otakrawl.downloader.middlewares.robots import RobotRules

    rules = RobotRules.parse("User-agent: *\nDisallow: /\n\nUser-agent: mybot\nDisallow:\nCrawl-delay: 2\n")
    assert not rules.can_fetch("Other/1.0", "https://s.example/a")
    assert rules.can_fetch("MyBot/1.0", "https://s.example/a")
    assert rules.crawl_delay("MyBot/1.0") == 2.0 and rules.crawl_delay("Other") is None
    assert RobotRules.parse("").can_fetch("x", "https://s.example/a")
    # Many wildcards: plain string searches, not a backtracking regular expression.
    slow = RobotRules.parse("User-agent: *\nDisallow: /" + "*a" * 200 + "b\n")
    assert slow.can_fetch("x", "https://s.example/" + "a" * 5000)


def test_robots_reads_only_the_first_500_kib(monkeypatch: pytest.MonkeyPatch) -> None:
    filler = "# " + "x" * 1000 + "\n"
    rules = "User-agent: *\nDisallow: /early\n" + filler * 600 + "Disallow: /late\n"
    _robots(monkeypatch, lambda r: httpx.Response(200, text=rules))
    early, late = _ask(RobotsTxtMiddleware(), "https://site.example/early", "https://site.example/late")
    assert early is not None and late is None  # past 500 KiB: not read


def test_robots_remembers_a_bounded_number_of_sites(monkeypatch: pytest.MonkeyPatch) -> None:
    _robots(monkeypatch, lambda r: httpx.Response(404))
    mw = RobotsTxtMiddleware(max_sites=3)
    assert _ask(mw, *(f"https://s{i}.example/" for i in range(10))) == [None] * 10
    assert list(mw._sites) == ["https://s7.example", "https://s8.example", "https://s9.example"]


def test_throttle_forgets_idle_hosts_in_a_broad_crawl() -> None:
    async def go() -> AutoThrottleMiddleware:
        mw = AutoThrottleMiddleware(start_delay=0.0, min_delay=0.0, max_hosts=5)
        for i in range(50):
            await mw.process_request(Request(f"https://h{i}.example/"))
        return mw

    mw = asyncio.run(go())
    assert len(mw._next_time) <= 6 and len(mw._locks) <= 6


# --- HttpCacheMiddleware ---------------------------------------------------------------------


def _cached_crawl(tmp: Any, cache: Any, url: str = "https://site.example/") -> Response | None:
    """One request through [cache, default headers] as the engine runs them; returns a cache hit."""

    async def go() -> Response | None:
        headers = DefaultHeadersMiddleware()
        request = Request(url)
        hit = await cache.process_request(request)
        if hit is not None:
            return hit
        await headers.process_request(request)  # fills Accept-Language after the lookup
        response = Response(url, 200, {"Content-Type": "text/html"}, b"page", request)
        await cache.process_response(request, response)
        cache.release(request)
        return None

    return asyncio.run(go())


def test_cache_vary_on_a_default_header_hits(tmp_path: Any) -> None:
    from otakrawl.downloader import HttpCacheMiddleware

    cache = HttpCacheMiddleware(tmp_path, vary=["accept-language"])
    assert _cached_crawl(tmp_path, cache) is None
    hit = _cached_crawl(tmp_path, cache)
    assert hit is not None and hit.body == b"page" and hit.request.meta["cached"] is True
    assert cache._paths == {}


def test_a_failed_cache_write_keeps_the_response(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from otakrawl.downloader import HttpCacheMiddleware

    cache = HttpCacheMiddleware(tmp_path)

    def full(*args: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cache, "_write", full)
    request = Request("https://site.example/")
    response = Response(request.url, 200, {}, b"page", request)
    assert asyncio.run(cache.process_response(request, response)) is response


def test_concurrent_cache_writes_do_not_collide(tmp_path: Any) -> None:
    from otakrawl.downloader import HttpCacheMiddleware

    cache = HttpCacheMiddleware(tmp_path)
    request = Request("https://site.example/")

    async def go() -> None:
        responses = [Response(request.url, 200, {}, b"page%d" % i, request) for i in range(20)]
        await asyncio.gather(*(cache.process_response(request, r) for r in responses))

    asyncio.run(go())
    files = [p.name for p in tmp_path.rglob("*") if p.is_file()]
    assert files == [cache.path_for(request).name]  # no temporary file left behind


def test_expired_cache_entries_are_deleted(tmp_path: Any) -> None:
    from otakrawl.downloader import HttpCacheMiddleware

    cache = HttpCacheMiddleware(tmp_path, expiration=60)
    request = Request("https://site.example/")
    path = cache.path_for(request)
    HttpCacheMiddleware._write(
        path, {"time": 0, "url": request.url, "status": 200, "headers": {}, "body": ""}
    )
    assert asyncio.run(cache.process_request(request)) is None
    assert not path.exists()


# --- RetryMiddleware: what is safe to send again ---------------------------------------------


def _retried(exc: Exception, method: str = "GET", **meta: Any) -> bool:
    request = Request("https://site.example/", method=method, meta=meta)
    return asyncio.run(RetryMiddleware().process_exception(request, exc)) is not None


def test_errors_of_the_request_itself_are_not_retried() -> None:
    assert not _retried(httpx.UnsupportedProtocol("Request URL has an unsupported protocol 'ftp://'"))
    assert not _retried(httpx.LocalProtocolError("Illegal header value"))
    assert not _retried(httpx.InvalidURL("bad"))
    assert _retried(httpx.ReadTimeout("slow")) and _retried(httpx.RemoteProtocolError("dropped"))


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_unsafe_methods_are_retried_only_when_not_sent(method: str) -> None:
    assert _retried(httpx.ConnectError("refused"), method)
    assert _retried(httpx.ConnectTimeout("no answer"), method)
    assert not _retried(httpx.ReadTimeout("slow"), method)  # the server may have acted on it
    assert not _retried(httpx.RemoteProtocolError("dropped"), method)
    assert _retried(httpx.ReadTimeout("slow"), method, retry_unsafe=True)
    assert _retried(httpx.ReadTimeout("slow"), "PUT")  # idempotent


# --- HttpFetcher: deadline, repeated headers -------------------------------------------------


def test_a_trickling_server_hits_the_total_timeout() -> None:
    from otakrawl.exceptions import TransientFetchError

    async def trickle() -> Any:
        while True:
            await asyncio.sleep(0.01)  # each read is quick: only the total deadline helps
            yield b"x"

    slow = httpx.Response(200, headers={"Content-Type": "text/html"}, content=trickle())
    with pytest.raises(TransientFetchError) as exc:
        _fetch(HttpFetcher(total_timeout=0.1), slow)
    assert asyncio.run(RetryMiddleware().process_exception(Request("https://site.example/"), exc.value))


def test_repeated_set_cookie_headers_stay_apart() -> None:
    cookies = [("Set-Cookie", "a=1; Expires=Wed, 21 Oct 2037 07:28:00 GMT"), ("Set-Cookie", "b=2")]
    reply = httpx.Response(200, headers=[*cookies, ("Vary", "Accept"), ("Vary", "Cookie")], content=b"")
    headers = _fetch(HttpFetcher(), reply).headers
    assert headers["set-cookie"].split("\n") == [v for _, v in cookies]
    assert headers["vary"] == "Accept, Cookie"
