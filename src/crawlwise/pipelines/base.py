from __future__ import annotations

from ..core.models import Item


class Pipeline:
    """Base pipeline: override any of the three hooks."""
    
    async def open(self) -> None:
        """Called once before the crawl starts."""
        
    async def process_item(self, item: Item) -> Item | None:
        """Return the (possibly changed) item, or ``None`` to drop it."""
        return item

    async def close(self) -> None:
        """Called once after the crawl ends, even on errors."""
