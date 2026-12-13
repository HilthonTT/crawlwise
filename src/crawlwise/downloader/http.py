from __future__ import annotations

import time

import httpx

from ..core.models import Request, Response
from ..downloader.base import BaseFetcher


class HttpFetcher(BaseFetcher):
    """Fast fetcher on a pooled :class:`httpx.AsyncClient`; no JavaScript."""

    def __init__(self, timeout: float = 30.0, http2: bool = False) -> None:
        self.client = httpx.AsyncClient(timeout=timeout, follow_redirects=True, http2=http2)

    async def fetch(self, request: Request) -> Response:
        start = time.perf_counter()
        r = await self.client.request(
            request.method, request.url, headers=request.headers, content=request.body
        )
        return Response(
            url=str(r.url),
            status=r.status_code,
            headers=dict(r.headers),
            body=r.content,
            request=request,
            elapsed=time.perf_counter() - start,
        )

    async def close(self) -> None:
        await self.client.aclose()
