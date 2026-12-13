from __future__ import annotations

import dataclasses

import httpx

from ...core.models import Request, Response
from .base import BaseMiddleware


class RetryMiddleware(BaseMiddleware):
    """Re-schedule requests that failed with a temporary status or a network error."""

    RETRY_CODES = frozenset({408, 429, 500, 502, 503, 504, 522, 524})

    def __init__(self, max_retries: int = 2) -> None:
        self.max_retries = max_retries

    def _retry(self, request: Request) -> Request | None:
        tries = request.meta.get("retry_times") or 0
        if tries >= self.max_retries:
            return None
        # replace() copies every field, including ones added to Request later.
        return dataclasses.replace(
            request,
            headers=dict(request.headers),
            meta={**request.meta, "retry_times": tries + 1},
            priority=request.priority - 1,
            dont_filter=True,
        )

    async def process_response(self, request: Request, response: Response) -> Response | Request:
        if response.status not in self.RETRY_CODES:
            return response
        return self._retry(request) or response

    async def process_exception(self, request: Request, exc: Exception) -> Request | None:
        # Transport errors only (timeouts, refused connections); never our own bugs.
        if isinstance(exc, httpx.TransportError):
            return self._retry(request)
        return None
