"""Shared test helpers: canned responses instead of the network."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest

from otakrawl.core import Engine, Request, Response, Spider
from otakrawl.downloader import BaseFetcher, FetcherRouter

#: (status, content type, body) for one request; a dict or list body is sent as JSON.
Reply = tuple[int, str, Any]


def json_reply(body: Any, status: int = 200) -> Reply:
    return status, "application/json", body


def html_reply(body: str, status: int = 200) -> Reply:
    return status, "text/html; charset=utf-8", body


class FakeFetcher(BaseFetcher):
    """Answers every request with ``handler(request)``, and records what was asked."""

    def __init__(self, handler: Callable[[Request], Reply]) -> None:
        self.handler = handler
        self.requests: list[Request] = []

    @property
    def urls(self) -> list[str]:
        return [r.url for r in self.requests]

    async def fetch(self, request: Request) -> Response:
        self.requests.append(request)
        status, ctype, body = self.handler(request)
        if not isinstance(body, (str, bytes)):
            body = json.dumps(body)
        if isinstance(body, str):
            body = body.encode()
        return Response(request.url, status, {"Content-Type": ctype}, body, request)


def offline(fetcher: BaseFetcher) -> dict[str, Any]:
    """Engine keyword arguments for a crawl that never leaves the process."""
    return {"middlewares": [], "fetcher": FetcherRouter(http=fetcher, auto_escalate=False)}


def run_spider(spider: Spider, fetcher: BaseFetcher, **engine_kwargs: Any) -> tuple[list[Any], Engine]:
    engine = Engine(spider, **{**offline(fetcher), **engine_kwargs})
    items = asyncio.run(engine.run())
    return items, engine


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Fail loudly if a test not marked ``network`` opens a real HTTP connection."""
    if request.node.get_closest_marker("network"):
        return
    import httpx

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("this test tried to use the network; mark it @pytest.mark.network")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
