from __future__ import annotations

import dataclasses
import random

import httpx

from ...core.models import Request, Response
from ...exceptions import TransientFetchError
from .base import BaseMiddleware


class RetryMiddleware(BaseMiddleware):
    """Re-schedule requests that failed with a temporary status or a network error.

    Network errors are :class:`httpx.TransportError` and
    :class:`~otakrawl.exceptions.TransientFetchError` (the browser's timeouts and
    connection failures).

    Each retry waits longer than the last: ``backoff * 2 ** n`` seconds (n = 0, 1, ...),
    capped at ``max_backoff`` and with +/-25% jitter, so that many failed requests
    do not all come back at once. The wait is passed to the engine as
    ``meta["retry_delay"]``. A server's ``Retry-After`` is honoured separately,
    by :class:`AutoThrottleMiddleware`.
    """

    RETRY_CODES = frozenset({408, 429, 500, 502, 503, 504, 522, 524})

    def __init__(self, max_retries: int = 2, backoff: float = 1.0, max_backoff: float = 60.0) -> None:
        self.max_retries = max_retries
        self.backoff = backoff
        self.max_backoff = max_backoff

    def delay_for(self, tries: int) -> float:
        """Seconds to wait before retry number ``tries + 1``."""
        if self.backoff <= 0:
            return 0.0
        return min(self.max_backoff, self.backoff * 2**tries) * random.uniform(0.75, 1.25)

    def _retry(self, request: Request) -> Request | None:
        tries = request.meta.get("retry_times") or 0
        if tries >= self.max_retries:
            return None
        # replace() copies every field, including ones added to Request later.
        return dataclasses.replace(
            request,
            headers=dict(request.headers),
            meta={**request.meta, "retry_times": tries + 1, "retry_delay": self.delay_for(tries)},
            priority=request.priority - 1,
            dont_filter=True,
        )

    async def process_response(self, request: Request, response: Response) -> Response | Request:
        if response.status not in self.RETRY_CODES:
            return response
        return self._retry(request) or response

    async def process_exception(self, request: Request, exc: Exception) -> Request | None:
        # Transport errors only (timeouts, refused connections, the browser's too); never our own bugs.
        if isinstance(exc, (httpx.TransportError, TransientFetchError)):
            return self._retry(request)
        return None
