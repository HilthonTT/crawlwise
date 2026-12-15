from __future__ import annotations

import importlib.util
import time
from collections.abc import Iterable
from fnmatch import fnmatchcase

import httpx

from ..core.models import Request, Response
from ..exceptions import ResponseSkipped
from .base import BaseFetcher

#: Media types worth downloading for parsing: pages, feeds, sitemaps and APIs.
#: Shell-style patterns; a response without a Content-Type is always accepted.
TEXT_TYPES: tuple[str, ...] = (
    "text/*",
    "application/json",
    "application/*+json",
    "application/x-ndjson",
    "application/xml",
    "application/*+xml",
    "application/javascript",
    "application/x-gzip",  # sitemap.xml.gz
    "application/gzip",
)

#: Default cap on a response body: 16 MiB.
MAX_BODY_SIZE = 16 * 1024 * 1024


class HttpFetcher(BaseFetcher):
    """Fast fetcher on a pooled :class:`httpx.AsyncClient`; no JavaScript.

    Bodies are streamed, so an unwanted one is dropped before it is downloaded.

    Args:
        timeout: Seconds for connecting and for each read.
        http2: Speak HTTP/2 where the server offers it (needs ``otakrawl[http2]``).
        max_body_size: Largest body in bytes; a larger one raises
            :class:`~otakrawl.exceptions.ResponseSkipped` (``None`` = no limit).
        allowed_types: Media types to download, as shell-style patterns; others raise
            :class:`~otakrawl.exceptions.ResponseSkipped`. Defaults to :data:`TEXT_TYPES`;
            ``None`` downloads everything (images, archives...).
        follow_redirects: Follow redirects inside the fetch. Off by default: in a crawl,
            :class:`~otakrawl.downloader.middlewares.RedirectMiddleware` follows them one
            hop at a time, so that robots.txt, ``allowed_domains`` and the duplicate
            filter check every hop. Turn it on to use the fetcher on its own.
    """

    def __init__(
        self,
        timeout: float = 30.0,
        http2: bool = False,
        max_body_size: int | None = MAX_BODY_SIZE,
        allowed_types: Iterable[str] | None = TEXT_TYPES,
        follow_redirects: bool = False,
    ) -> None:
        if http2 and importlib.util.find_spec("h2") is None:
            raise ImportError('HttpFetcher(http2=True) needs the h2 package: pip install "otakrawl[http2]"')
        self.client = httpx.AsyncClient(timeout=timeout, follow_redirects=follow_redirects, http2=http2)
        self.max_body_size = max_body_size
        self.allowed_types = tuple(allowed_types) if allowed_types is not None else None

    def type_allowed(self, mime: str) -> bool:
        """Whether a body of media type ``mime`` (no parameters) is downloaded."""
        if self.allowed_types is None or not mime:
            return True
        return any(fnmatchcase(mime, pattern) for pattern in self.allowed_types)

    async def fetch(self, request: Request) -> Response:
        start = time.perf_counter()
        async with self.client.stream(
            request.method, request.url, headers=request.headers, content=request.body
        ) as r:
            mime = r.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if not self.type_allowed(mime):
                raise ResponseSkipped(request.url, "content_type", mime)
            limit = self.max_body_size
            declared = r.headers.get("content-length", "")
            if limit is not None and declared.isdigit() and int(declared) > limit:
                raise ResponseSkipped(request.url, "too_large", f"{declared} bytes")
            chunks: list[bytes] = []
            size = 0
            async for chunk in r.aiter_bytes():
                size += len(chunk)
                if limit is not None and size > limit:  # Content-Length can be absent or wrong
                    raise ResponseSkipped(request.url, "too_large", f"over {limit} bytes")
                chunks.append(chunk)
        return Response(
            url=str(r.url),
            status=r.status_code,
            headers=dict(r.headers),
            body=b"".join(chunks),
            request=request,
            elapsed=time.perf_counter() - start,
        )

    async def close(self) -> None:
        await self.client.aclose()
