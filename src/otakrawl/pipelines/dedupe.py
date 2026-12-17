from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from ..core.models import Item
from .base import Pipeline

log = logging.getLogger(__name__)


class DedupePipeline(Pipeline):
    """Drop items whose chosen fields (or whole content) were already seen.

    With ``keys``, an item that lacks one of them (or has it as ``None``) cannot be
    compared: it passes through, and is counted as ``dedupe_missing_keys`` in the
    engine's stats.

    In a resumable crawl, what was seen before the stop is kept with the job.
    """

    def __init__(self, keys: list[str] | None = None) -> None:
        self.keys = list(keys) if keys else None
        self.seen: set[str] = set()

    async def process_item(self, item: Item) -> Item | None:
        if self.keys:
            subset = {k: item.get(k) for k in self.keys}
            if any(v is None for v in subset.values()):
                if self.stats is not None:
                    self.stats["dedupe_missing_keys"] += 1
                else:
                    log.debug("Not deduplicating an item without %s: %.80r", self.keys, item)
                return item
        else:
            subset = dict(item)
        digest = hashlib.sha1(json.dumps(subset, sort_keys=True, default=str).encode()).hexdigest()
        if digest in self.seen:
            return None
        self.seen.add(digest)
        return item

    def get_state(self) -> list[str]:
        return sorted(self.seen)

    def set_state(self, state: Any) -> None:
        self.seen.update(state or ())
