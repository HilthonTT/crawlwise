from __future__ import annotations

from ...core.models import Request, Response


class BaseMiddleware:
    """Hooks around a fetch, with pass-through defaults; override only what you need.

    ``process_request`` may return a :class:`Response` to skip the fetch.
    ``process_response`` may return a :class:`Request` to schedule it instead.
    ``process_exception`` may return a :class:`Request` to retry after a fetch error.
    ``close`` is called once when the crawl ends, to release connections or files.

    Three optional scheduling hooks let a middleware that holds requests back
    (such as :class:`AutoThrottleMiddleware`) keep workers free meanwhile: the
    engine asks ``ready_in`` before it takes a request from the queue, prefers
    one that need not wait, calls ``claim`` when it takes it, and ``release``
    once it is done with it, whether or not the request reached this middleware.
    """

    async def process_request(self, request: Request) -> Response | None:
        return None

    async def process_response(self, request: Request, response: Response) -> Response | Request:
        return response

    async def process_exception(self, request: Request, exc: Exception) -> Request | None:
        return None

    def ready_in(self, request: Request) -> float:
        """Seconds before ``process_request`` would let ``request`` through without waiting."""
        return 0.0

    def claim(self, request: Request) -> None:
        """The engine has taken ``request`` from the queue and is about to process it."""

    def release(self, request: Request) -> None:
        """The engine is done with ``request`` (fetched, skipped, failed or retried)."""

    async def close(self) -> None:
        """Release resources; the default has none."""
