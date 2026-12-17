"""Saving a crawl's queue and duplicate filter so it can stop and resume later."""

from __future__ import annotations

import base64
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import Request
from .spider import Spider

log = logging.getLogger(__name__)

STATE_VERSION = 1
#: Unsaveable requests named one by one in the log; past this, only their number.
_NAMED_LOSSES = 10


def _method_name(fn: Callable[..., Any] | None, spider: Spider) -> str | None:
    """The name of ``fn``; ``ValueError`` if it is not a method of ``spider``."""
    if fn is None:
        return None
    name = getattr(fn, "__name__", "")
    if getattr(fn, "__self__", None) is not spider or getattr(spider, name, None) is None:
        raise ValueError(name)
    return name


def _jsonable(value: Any) -> Any:
    """``value`` with sets, frozensets and tuples (at any depth) turned into lists."""
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        items = [_jsonable(v) for v in value]
        try:
            return sorted(items)  # a stable file for a stable set
        except TypeError:
            return items
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _request_data(request: Request, spider: Spider) -> tuple[dict[str, Any] | None, str]:
    """A JSON-ready copy of ``request``, or ``None`` and the reason it cannot be saved."""
    try:
        callback = _method_name(request.callback, spider)
    except ValueError:
        return None, f"its callback {request.callback!r} is not a method of the spider"
    try:
        errback = _method_name(request.errback, spider)
    except ValueError:
        return None, f"its errback {request.errback!r} is not a method of the spider"
    data = {
        "url": request.url,
        "callback": callback,
        "errback": errback,
        "method": request.method,
        "headers": request.headers,
        "body": base64.b64encode(request.body).decode("ascii") if request.body is not None else None,
        "meta": _jsonable(request.meta),
        "priority": request.priority,
        "depth": request.depth,
        "dont_filter": request.dont_filter,
        "fetcher": request.fetcher,
    }
    try:
        json.dumps(data)
    except (TypeError, ValueError) as exc:
        return None, f"its meta is not JSON ({exc})"
    return data, ""


def request_to_dict(request: Request, spider: Spider) -> dict[str, Any] | None:
    """A JSON-ready copy of ``request``, or ``None`` if it cannot be saved.

    Only callbacks and errbacks that are methods of ``spider`` can be saved
    (by name), and ``meta`` must be JSON-serialisable once sets, frozensets and
    tuples are turned into lists (they come back as lists).
    """
    return _request_data(request, spider)[0]


def _spider_method(spider: Spider, name: str, role: str) -> Callable[..., Any]:
    method = getattr(spider, name, None)
    if not callable(method):
        raise LookupError(f"the {role} {name!r} is not a method of spider {spider.name!r} any more")
    return method


def request_from_dict(data: dict[str, Any], spider: Spider) -> Request:
    """The inverse of :func:`request_to_dict`.

    ``LookupError`` if the spider no longer has the saved callback or errback.
    """
    body = data.get("body")
    callback = data.get("callback")
    errback = data.get("errback")  # absent in states saved before errbacks existed
    return Request(
        url=data["url"],
        callback=_spider_method(spider, callback, "callback") if callback else None,
        errback=_spider_method(spider, errback, "errback") if errback else None,
        method=data.get("method", "GET"),
        headers=dict(data.get("headers") or {}),
        body=base64.b64decode(body) if body is not None else None,
        meta=dict(data.get("meta") or {}),
        priority=int(data.get("priority", 0)),
        depth=int(data.get("depth", 0)),
        dont_filter=bool(data.get("dont_filter", False)),
        fetcher=data.get("fetcher", "http"),
    )


@dataclass
class SavedCrawl:
    """What a job folder holds for an unfinished crawl."""

    requests: list[Request] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    scheduled: int = 0
    #: What each pipeline's ``get_state()`` returned, in pipeline order.
    pipelines: list[Any] = field(default_factory=list)


class JobState:
    """A crawl's state in ``directory/state.json``.

    Written when a crawl stops before its end (interrupted, cancelled, failed)
    and at each checkpoint while it runs; deleted when a crawl finishes, so the
    next run starts afresh.
    """

    def __init__(self, directory: str | Path, spider: Spider) -> None:
        self.directory = Path(directory)
        self.spider = spider
        self.path = self.directory / "state.json"

    def load(self) -> SavedCrawl | None:
        """The saved crawl, or ``None`` when there is none to resume."""
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return None
        except ValueError as exc:
            raise ValueError(f"{self.path} is damaged ({exc}); delete it to start over") from exc
        if data.get("version") != STATE_VERSION:
            raise ValueError(
                f"{self.path} was written by another version of otakrawl; delete it to start over"
            )
        if data.get("spider") != self.spider.name:
            raise ValueError(
                f"{self.path} belongs to spider {data.get('spider')!r}, not {self.spider.name!r}; "
                "use another job_dir"
            )
        try:
            requests = [request_from_dict(r, self.spider) for r in data["requests"]]
        except LookupError as exc:
            raise ValueError(
                f"{self.path} cannot be resumed: {exc} (the spider changed since it was saved); "
                "delete it to start over"
            ) from exc
        return SavedCrawl(
            requests=requests,
            seen=set(data["seen"]),
            scheduled=int(data["scheduled"]),
            pipelines=list(data.get("pipelines") or []),
        )

    def save(
        self, requests: list[Request], seen: set[str], scheduled: int, pipelines: list[Any] | None = None
    ) -> int:
        """Write the state atomically; return how many requests could not be saved.

        ``pipelines`` holds each pipeline's state; one that is not JSON is saved as ``None``.
        """
        saved: list[dict[str, Any]] = []
        lost = 0
        for request in requests:
            data, reason = _request_data(request, self.spider)
            if data is not None:
                saved.append(data)
                continue
            lost += 1
            if lost <= _NAMED_LOSSES:
                log.warning("Cannot save %s to resume later: %s; it is lost", request.url, reason)
        if lost > _NAMED_LOSSES:
            log.warning("%d request(s) in all could not be saved and are lost", lost)
        states: list[Any] = []
        for i, state in enumerate(pipelines or []):
            try:
                json.dumps(state)
            except (TypeError, ValueError):
                log.warning("The state of pipeline %d is not JSON; it is not saved", i)
                state = None
            states.append(state)
        data = {
            "version": STATE_VERSION,
            "spider": self.spider.name,
            "scheduled": scheduled,
            "seen": sorted(seen),
            "requests": saved,
            "pipelines": states,
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data), "utf-8")
        os.replace(tmp, self.path)
        return lost

    def clear(self) -> None:
        """Forget the saved state: the crawl is complete."""
        self.path.unlink(missing_ok=True)
