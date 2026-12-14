from __future__ import annotations

from ...core.models import Request, Response


class BaseMiddleware:
    """Hooks around a fetch, with pass-through defaults; override only what you need.

    ``process_request`` may return a :class:`Response` to skip the fetch.
    ``process_response`` may return a :class:`Request` to schedule it instead.
    ``process_exception`` may return a :class:`Request` to retry after a fetch error.
    """

    async def process_request(self, request: Request) -> Response | None:
        return None

    async def process_response(self, request: Request, response: Response) -> Response | Request:
        return response

    async def process_exception(self, request: Request, exc: Exception) -> Request | None:
        return None
