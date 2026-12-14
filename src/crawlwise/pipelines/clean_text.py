from __future__ import annotations

from ..core.models import Item
from .base import Pipeline


class CleanTextPipeline(Pipeline):
    """Collapse whitespace in every string field."""
    
    async def process_item(self, item: Item) -> Item:
        for key, value in list(item.items()):
            if isinstance(value, str):
                item[key] = " ".join(value.split())
        return item
