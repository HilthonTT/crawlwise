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


def _escalations(content_type: str) -> int:
    browser = FakeFetcher(lambda r: (200, "text/html", "<p>rendered</p>"))
    blocked = FakeFetcher(lambda r: (503, content_type, "x" * 5000))
    asyncio.run(FetcherRouter(http=blocked, browser=browser).fetch(Request("https://api.example/x")))
    return len(browser.requests)


def test_json_errors_are_not_sent_to_the_browser() -> None:
    assert _escalations("application/json") == 0


def test_blocked_html_is_escalated() -> None:
    assert _escalations("text/html; charset=utf-8") == 1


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
    [blocked] = _ask(RobotsTxtMiddleware(), "https://site.example/page")
    assert blocked is not None and blocked.status == 403
    assert blocked.request.meta["robots_unreachable"] is True


def test_robots_network_error_disallows_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    _robots(monkeypatch, refuse)
    [blocked] = _ask(RobotsTxtMiddleware(), "https://site.example/page")
    assert blocked is not None and blocked.request.meta["robots_unreachable"] is True


@pytest.mark.parametrize("status", [401, 403, 404, 410])
def test_robots_client_errors_allow_everything(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    _robots(monkeypatch, lambda r: httpx.Response(status))
    assert _ask(RobotsTxtMiddleware(), "https://site.example/page") == [None]


def test_unreachable_robots_is_asked_again_later(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([httpx.Response(503), httpx.Response(200, text="User-agent: *\nDisallow:\n")])
    seen = _robots(monkeypatch, lambda r: next(answers))
    mw = RobotsTxtMiddleware(unreachable_retry=0)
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
        self.headers: dict[str, str] = {}
        self.closed = False

    async def route(self, pattern: str, handler: Any) -> None:
        self.routes.append(pattern)

    async def set_extra_http_headers(self, headers: dict[str, str]) -> None:
        self.headers = headers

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
    assert page.routes == ["**/*"] and page.headers == {"X-Test": "1"} and page.closed
    assert fetcher._context is None and fetcher._pw is None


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
