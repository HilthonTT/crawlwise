from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import IO

from ..core.models import Item
from .base import Pipeline

log = logging.getLogger(__name__)


class JsonLinesPipeline(Pipeline):
    """Write one JSON object per line.

    Lines are written in batches from a worker thread, so the disk never holds up
    the crawl: a batch goes out once it holds ``flush_every`` lines, or once the
    oldest buffered line is ``flush_interval`` seconds old (checked with each
    item and by a timer, so a quiet spell does not leave lines in memory).
    :meth:`close` writes the rest, and the engine calls it on every stop (Ctrl+C
    included); a resumable crawl's checkpoints flush too. If the process is
    killed outright, at most about ``flush_interval`` seconds of lines are lost.

    The file is started afresh, except when a resumable crawl continues: then
    new lines are appended to those of the earlier run (after a line break, if
    a kill left the last line unfinished).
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
        self._timer: asyncio.Task[None] | None = None
        # Batches being written; a write is never cancelled halfway (see _flush).
        self._writes: set[asyncio.Future[None]] = set()

    def _open_file(self) -> IO[str]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.resumed:
            return self.path.open("w", encoding="utf-8")
        unfinished = False
        try:
            with self.path.open("rb") as fh:
                if fh.seek(0, 2) > 0:
                    fh.seek(-1, 2)
                    unfinished = fh.read(1) != b"\n"
        except FileNotFoundError:
            pass
        out = self.path.open("a", encoding="utf-8")
        if unfinished:
            out.write("\n")  # end the cut-off line, so it cannot swallow the next record
        return out

    async def open(self) -> None:
        self._fh = await asyncio.to_thread(self._open_file)
        self._last_flush = time.monotonic()
        if self.flush_interval > 0:
            self._timer = asyncio.create_task(self._flush_periodically())

    async def _flush_periodically(self) -> None:
        while True:
            await asyncio.sleep(self.flush_interval)
            if self._buffer and time.monotonic() - self._last_flush >= self.flush_interval:
                try:
                    await self._flush()
                except Exception:
                    log.exception("Writing to %s failed", self.path)

    async def process_item(self, item: Item) -> Item:
        if self._fh is None:
            raise RuntimeError("JsonLinesPipeline.open() was not called")
        if not self._buffer:
            self._last_flush = time.monotonic()  # the age of a batch counts from its first line
        self._buffer.append(json.dumps(item, ensure_ascii=False, default=str) + "\n")
        due = time.monotonic() - self._last_flush >= self.flush_interval
        if len(self._buffer) >= self.flush_every or due:
            await self._flush()
        return item

    async def checkpoint(self) -> None:
        await self._flush()

    async def _flush(self) -> None:
        lines, self._buffer = self._buffer, []
        self._last_flush = time.monotonic()
        if lines:
            # Shielded: if the caller is cancelled, the batch is still written, in its turn,
            # and close() waits for it before it closes the file.
            write = asyncio.ensure_future(self._write_batch(lines))
            self._writes.add(write)
            write.add_done_callback(self._writes.discard)
            await asyncio.shield(write)

    async def _write_batch(self, lines: list[str]) -> None:
        async with self._lock:  # batches never interleave
            await asyncio.to_thread(self._write, lines)

    def _write(self, lines: list[str]) -> None:
        if self._fh is None:
            raise RuntimeError("JsonLinesPipeline is closed")
        self._fh.writelines(lines)
        self._fh.flush()

    async def close(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            await asyncio.gather(self._timer, return_exceptions=True)
            self._timer = None
        if self._fh is None:
            return
        try:
            await self._flush()
        finally:
            for result in await asyncio.gather(*self._writes, return_exceptions=True):
                if isinstance(result, Exception):
                    log.error("Writing to %s failed: %r", self.path, result)
            self._fh.close()
            self._fh = None
