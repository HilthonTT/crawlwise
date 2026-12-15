from __future__ import annotations

from typing import Any

from ..core.models import Item


class Pipeline:
    """Base pipeline: override any of the hooks.

    In a resumable crawl (``Engine(job_dir=...)``) the engine sets :attr:`resumed`
    before :meth:`open`, and saves what :meth:`get_state` returns with the job, to
    hand it back to :meth:`set_state` (before :meth:`open`) on the next run.
    """

    #: ``True`` when this run continues a crawl that stopped early: append to
    #: outputs instead of starting them afresh.
    resumed: bool = False

    async def open(self) -> None:
        """Called once before the crawl starts."""

    async def process_item(self, item: Item) -> Item | None:
        """Return the (possibly changed) item, or ``None`` to drop it.

        An exception drops this item only: the engine counts it as
        ``pipeline_errors``, logs it and goes on with the rest of the page.
        """
        return item

    async def close(self) -> None:
        """Called once after the crawl ends, even on errors."""

    def get_state(self) -> Any:
        """JSON-ready state to keep when a resumable crawl stops early; ``None`` for none."""
        return None

    def set_state(self, state: Any) -> None:
        """Take back what :meth:`get_state` returned when the crawl stopped."""
