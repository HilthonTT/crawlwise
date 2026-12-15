from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import IO

from ..core.models import Item
from .base import Pipeline


class JsonLinesPipeline(Pipeline):
    """Write one JSON object per line.

    Lines are written in batches from a worker thread, so the disk never holds up
    the crawl: a batch goes out once it holds ``flush_every`` lines, or with the
    first item that comes ``flush_interval`` seconds after the last batch.
    :meth:`close` writes the rest, and the engine calls it on every stop (Ctrl+C
    included), so no line is lost unless the process is killed outright.

    The file is started afresh, except when a resumable crawl continues: then
    new lines are appended to those of the earlier run.
    """

    def __init__(
        self, path: str | Path = "output.jsonl", flush_every: int = 100, flush_interval: float = 1.0
    ) -> None:
        self.path = Path(path)
        self.flush_every = flush_every
        self.flush_interval = flush_interval
        self._fh: IO[str] | None = None
        self._buffer: list[str] = []
        self._last_flush = time.monotonic()
        self._lock = asyncio.Lock()

    def _open_file(self) -> IO[str]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return self.path.open("a" if self.resumed else "w", encoding="utf-8")

    async def open(self) -> None:
        self._fh = await asyncio.to_thread(self._open_file)
        self._last_flush = time.monotonic()

    async def process_item(self, item: Item) -> Item:
        if self._fh is None:
            raise RuntimeError("JsonLinesPipeline.open() was not called")
        self._buffer.append(json.dumps(item, ensure_ascii=False, default=str) + "\n")
        due = time.monotonic() - self._last_flush >= self.flush_interval
        if len(self._buffer) >= self.flush_every or due:
            await self._flush()
        return item

    async def _flush(self) -> None:
        lines, self._buffer = self._buffer, []
        self._last_flush = time.monotonic()
        if lines:
            async with self._lock:  # batches never interleave
                await asyncio.to_thread(self._write, lines)

    def _write(self, lines: list[str]) -> None:
        if self._fh is None:
            raise RuntimeError("JsonLinesPipeline is closed")
        self._fh.writelines(lines)
        self._fh.flush()

    async def close(self) -> None:
        if self._fh is None:
            return
        try:
            await self._flush()
        finally:
            self._fh.close()
            self._fh = None
