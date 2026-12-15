from __future__ import annotations

import json
from pathlib import Path
from typing import IO

from ..core.models import Item
from .base import Pipeline


class JsonLinesPipeline(Pipeline):
    """Write one JSON object per line. Lines are flushed as written, so a crash keeps them.

    The file is started afresh, except when a resumable crawl continues: then
    new lines are appended to those of the earlier run.
    """

    def __init__(self, path: str | Path = "output.jsonl") -> None:
        self.path = Path(path)
        self._fh: IO[str] | None = None

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("a" if self.resumed else "w", encoding="utf-8", buffering=1)

    async def process_item(self, item: Item) -> Item:
        if self._fh is None:
            raise RuntimeError("JsonLinesPipeline.open() was not called")
        self._fh.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
        return item

    async def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None
