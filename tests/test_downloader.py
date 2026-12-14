"""Fetchers and downloader middlewares."""

from __future__ import annotations

import asyncio
import random
from typing import Any

import httpx
import pytest

from otakrawl.core import Request, Response
from otakrawl.downloader import (
    AutoThrottleMiddleware,
    DefaultHeadersMiddleware,
    FetcherRouter,
    RobotsTxtMiddleware,
)
from otakrawl.downloader.middlewares import DEFAULT_USER_AGENT, robots

from .conftest import FakeFetcher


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
