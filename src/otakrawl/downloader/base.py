from __future__ import annotations

from abc import ABC, abstractmethod

from ..core.models import Request, Response


class BaseFetcher(ABC):
    """Interface used by the engine: turn a :class:`Request` into a :class:`Response`."""

    @abstractmethod
    async def fetch(self, request: Request) -> Response: ...

    async def close(self) -> None:  # noqa: B027 - optional hook, deliberatly empty
        """Release connections or browser processes."""
