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
    connection failures), except those that say the request itself is wrong
    (:class:`httpx.UnsupportedProtocol`, :class:`httpx.LocalProtocolError`): they would
    fail the same way again.

    A request whose method is not idempotent (``POST``, ``PATCH``...) is retried after
    a network error only if it cannot have reached the server (the connection was
    never made: :class:`httpx.ConnectError`, :class:`httpx.ConnectTimeout`,
    :class:`httpx.PoolTimeout`). After a read timeout or a dropped connection the
    server may already have acted on it, so it is retried only with
    ``meta["retry_unsafe"] = True``. Retries on a status (``RETRY_CODES``) are the
    same for every method.

    Each retry waits longer than the last: ``backoff * 2 ** n`` seconds (n = 0, 1, ...),
    capped at ``max_backoff`` and with +/-25% jitter, so that many failed requests
    do not all come back at once. The wait is passed to the engine as
    ``meta["retry_delay"]``. A server's ``Retry-After`` is honoured separately,
    by :class:`AutoThrottleMiddleware`.
    """

    RETRY_CODES = frozenset({408, 429, 500, 502, 503, 504, 522, 524})
    #: Methods that may be sent twice with the same effect (RFC 9110, 9.2.2).
    IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE", "PUT", "DELETE"})
    #: Transport errors raised before anything was sent: safe to retry for any method.
    NOT_SENT_ERRORS: tuple[type[Exception], ...] = (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
    )
    #: Transport errors caused by the request itself: a retry fails the same way.
    PERMANENT_ERRORS: tuple[type[Exception], ...] = (httpx.UnsupportedProtocol, httpx.LocalProtocolError)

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
        if not isinstance(exc, (httpx.TransportError, TransientFetchError)):
            return None
        if isinstance(exc, self.PERMANENT_ERRORS):
            return None
        if (
            request.method.upper() not in self.IDEMPOTENT_METHODS
            and not isinstance(exc, self.NOT_SENT_ERRORS)
            and not request.meta.get("retry_unsafe")
        ):
            return None  # the server may have acted on it already: sending it again could repeat that
        return self._retry(request)
