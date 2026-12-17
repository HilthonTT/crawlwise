from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import time
import uuid
from collections.abc import Collection
from pathlib import Path
from typing import Any

from ...core.models import Request, Response, get_header
from .base import BaseMiddleware

log = logging.getLogger(__name__)


class HttpCacheMiddleware(BaseMiddleware):
    """Keep responses on disk and answer repeated requests from there.

    Meant for developing spiders: run the crawl once, then iterate on the parsing
    code without contacting the site again. A hit is served without a download,
    so it is neither throttled nor checked against robots.txt (it was allowed
    when it was fetched), and it carries ``meta["cached"] = True``.

    Entries are keyed by :attr:`Request.fingerprint` (method, canonical URL and
    body), plus the request headers named in ``vary``. Files are read and written
    in a worker thread, so the event loop never waits on the disk.

    The key is computed once, when the request is first seen, and the response is
    stored under that same key, so headers that later middlewares fill in (such
    as :class:`DefaultHeadersMiddleware`'s ``Accept-Language``) never make the
    entry written differ from the one looked up. An entry found expired is
    deleted. A failed write is logged and the response is still delivered.

    Requests that carry an ``Authorization`` or ``Cookie`` header are not cached
    unless ``cache_private`` is set, so logged-in pages stay off the disk. Only
    headers on the request are seen: cookies that the HTTP client keeps in its own
    jar are not.

    Args:
        directory: Where entries are stored, one JSON file each.
        expiration: Seconds an entry stays fresh; ``None`` or ``0`` keeps it forever.
        statuses: Statuses worth caching; ``None`` means every 2xx.
        vary: Request headers whose values are part of the key, e.g.
            ``["accept-language"]``. With none, keys are those of earlier versions.
        cache_private: Also cache requests with ``Authorization`` or ``Cookie``.
    """

    def __init__(
        self,
        directory: str | Path = ".otakrawl_cache",
        expiration: float | None = 24 * 3600,
        statuses: Collection[int] | None = None,
        vary: Collection[str] = (),
        cache_private: bool = False,
    ) -> None:
        self.directory = Path(directory)
        self.expiration = expiration
        self.statuses = frozenset(statuses) if statuses is not None else None
        self.vary = tuple(sorted({name.lower() for name in vary}))
        self.cache_private = cache_private
        #: Entry path of each request seen by process_request, by id, until released.
        self._paths: dict[int, Path] = {}

    def path_for(self, request: Request) -> Path:
        key = request.fingerprint
        if self.vary:
            extra = "".join(f"\n{name}:{get_header(request.headers, name) or ''}" for name in self.vary)
            key = hashlib.sha1((key + extra).encode()).hexdigest()
        return self.directory / key[:2] / f"{key}.json"

    def _private(self, request: Request) -> bool:
        """Whether the request is a logged-in one that must not be cached."""
        if self.cache_private:
            return False
        return any(get_header(request.headers, name) for name in ("authorization", "cookie"))

    def _cacheable(self, status: int) -> bool:
        return status in self.statuses if self.statuses is not None else 200 <= status < 300

    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            entry = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(entry, dict):
            return None
        try:
            stored = float(entry.get("time", 0))
        except (TypeError, ValueError):
            stored = 0.0
        if self.expiration and time.time() - stored > self.expiration:
            try:
                path.unlink(missing_ok=True)  # it would never be served again
            except OSError:
                pass
            return None
        return entry

    @staticmethod
    def _write(path: Path, entry: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # One temporary file per write: two workers may store the same entry at once.
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(entry), "utf-8")
            os.replace(tmp, path)  # atomic: a reader never sees half an entry
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def release(self, request: Request) -> None:
        self._paths.pop(id(request), None)

    async def process_request(self, request: Request) -> Response | None:
        if self._private(request):
            return None
        path = self._paths[id(request)] = self.path_for(request)
        entry = await asyncio.to_thread(self._read, path)
        if entry is None:
            return None
        try:
            body = base64.b64decode(entry["body"])
            response = Response(
                url=entry["url"],
                status=int(entry["status"]),
                headers=dict(entry["headers"]),
                body=body,
                request=request,
            )
        except (KeyError, TypeError, ValueError):
            return None  # an entry from an older or damaged cache: fetch again
        self._paths.pop(id(request), None)  # a hit is not stored again
        request.meta["cached"] = True
        return response

    async def process_response(self, request: Request, response: Response) -> Response | Request:
        # The key the request was looked up under, before later middlewares added headers.
        path = self._paths.pop(id(request), None)
        if request.meta.get("cached") or self._private(request) or not self._cacheable(response.status):
            return response
        entry = {
            "time": time.time(),
            "url": response.url,
            "status": response.status,
            "headers": response.headers,
            "body": base64.b64encode(response.body).decode("ascii"),
        }
        path = path or self.path_for(request)
        try:
            await asyncio.to_thread(self._write, path, entry)
        except OSError as exc:  # a full or read-only disk must not cost the page
            log.warning("Could not cache %s in %s: %r", request.url, path, exc)
        return response
