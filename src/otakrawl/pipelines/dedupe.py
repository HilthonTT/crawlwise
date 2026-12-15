from __future__ import annotations

import hashlib
import json
from typing import Any

from ..core.models import Item
from .base import Pipeline


class DedupePipeline(Pipeline):
    """Drop items whose chosen fields (or whole content) were already seen.

    In a resumable crawl, what was seen before the stop is kept with the job.
    """

    def __init__(self, keys: list[str] | None = None) -> None:
        self.keys = list(keys) if keys else None
        self.seen: set[str] = set()

    async def process_item(self, item: Item) -> Item | None:
        subset = {k: item.get(k) for k in self.keys} if self.keys else dict(item)
        digest = hashlib.sha1(json.dumps(subset, sort_keys=True, default=str).encode()).hexdigest()
        if digest in self.seen:
            return None
        self.seen.add(digest)
        return item

    def get_state(self) -> list[str]:
        return sorted(self.seen)

    def set_state(self, state: Any) -> None:
        self.seen.update(state or ())
