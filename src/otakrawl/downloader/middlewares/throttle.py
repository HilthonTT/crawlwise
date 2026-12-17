from __future__ import annotations

import asyncio
import random
from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from ...core.models import Request, Response, get_header, url_host
from .base import BaseMiddleware


def retry_after_seconds(headers: dict[str, str]) -> float | None:
    """Parse a ``Retry-After`` header given as seconds or as an HTTP date."""
    value = get_header(headers, "retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:  # "-0000" means UTC with no zone given
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


class AutoThrottleMiddleware(BaseMiddleware):
    """Per-site politeness delay that adapts to server latency (Scrapy's AutoThrottle).

    Requests to the same host are spaced by the host's delay however many
    workers run; different hosts are fetched in parallel. The delay moves
    halfway toward the observed latency after each response, doubles on 429/503,
    and never drops below the host's entry in ``site_delays``, nor below the
    ``Crawl-delay`` of its robots.txt (``meta["crawl_delay"]``, set by
    :class:`RobotsTxtMiddleware`, which runs first). Only successful
    (2xx) responses may lower it: error pages come back fast and say nothing
    about the server's load. A ``Retry-After`` header holds back every request
    to that host until it has passed.

    It also tells the engine (through :meth:`ready_in`) how long a request would
    wait, so that a worker serves another host meanwhile rather than queue here.

    In a broad crawl, once more than ``max_hosts`` hosts are tracked, those that are
    idle (their next slot has passed and no request to them is in progress) are
    forgotten: their next request starts again from ``start_delay``.
    """

    def __init__(
        self,
        start_delay: float = 1.0,
        min_delay: float = 0.25,
        max_delay: float = 30.0,
        site_delays: dict[str, float] | None = None,
        max_hosts: int = 10_000,
    ) -> None:
        self.start_delay = start_delay
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.site_delays = {k.lower(): v for k, v in (site_delays or {}).items()}
        self.max_hosts = max_hosts
        self._delay: dict[str, float] = {}
        #: Crawl-delay each host's robots.txt asks for, as last seen.
        self._robots_delay: dict[str, float] = {}
        self._next_time: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # Requests the engine has taken but that have not reached process_request yet.
        self._claims: dict[int, str] = {}
        self._claimed: Counter[str] = Counter()

    def floor_for(self, url: str) -> float:
        """Shortest delay the host of ``url`` asked for: ``site_delays`` or its robots.txt."""
        site = url_host(url)
        return max(self.site_delays.get(site, 0.0), self._robots_delay.get(site, 0.0))

    def delay_for(self, url: str) -> float:
        """Current delay for the host of ``url``."""
        return max(self._delay.get(url_host(url), self.start_delay), self.floor_for(url))

    def next_slot_in(self, url: str) -> float:
        """Seconds until the next request to this host may start (negative = now)."""
        return self._next_time.get(url_host(url), 0.0) - asyncio.get_running_loop().time()

    def ready_in(self, request: Request) -> float:
        site = url_host(request.url)
        wait = self.next_slot_in(request.url)
        lock = self._locks.get(site)
        if self._claimed[site] or (lock is not None and lock.locked()):
            # Another request to this host is about to take the next slot: this one comes after it.
            wait = max(wait, 0.0) + self.delay_for(request.url)
        return wait

    def claim(self, request: Request) -> None:
        site = url_host(request.url)
        self._claims[id(request)] = site
        self._claimed[site] += 1

    def release(self, request: Request) -> None:
        self._unclaim(request)

    def _unclaim(self, request: Request) -> None:
        site = self._claims.pop(id(request), None)
        if site is not None:
            self._claimed[site] -= 1
            if self._claimed[site] <= 0:
                del self._claimed[site]

    def _forget_idle_hosts(self) -> None:
        """Drop the state of idle hosts once more than ``max_hosts`` are tracked."""
        if len(self._next_time) <= self.max_hosts:
            return
        now = asyncio.get_running_loop().time()
        for site, next_time in list(self._next_time.items()):
            lock = self._locks.get(site)
            if next_time > now or self._claimed.get(site) or (lock is not None and lock.locked()):
                continue
            for state in (self._next_time, self._delay, self._robots_delay, self._locks):
                state.pop(site, None)

    async def process_request(self, request: Request) -> None:
        self._unclaim(request)
        site = url_host(request.url)
        if site not in self._next_time:
            self._forget_idle_hosts()
        if "crawl_delay" in request.meta:  # robots.txt was checked: follow what it says now
            crawl_delay = request.meta["crawl_delay"]
            if crawl_delay:
                self._robots_delay[site] = float(crawl_delay)
            else:
                self._robots_delay.pop(site, None)
        async with self._locks.setdefault(site, asyncio.Lock()):
            loop = asyncio.get_running_loop()
            # Check again after each sleep: a Retry-After may have pushed the slot back meanwhile.
            while (wait := self._next_time.get(site, 0.0) - loop.time()) > 0:
                await asyncio.sleep(wait)
            # +/-20% jitter avoids a perfectly regular rhythm, but never undercuts a
            # published rate limit (site_delays or robots.txt).
            jittered = self.delay_for(request.url) * random.uniform(0.8, 1.2)
            self._next_time[site] = loop.time() + max(jittered, self.floor_for(request.url))

    async def process_response(self, request: Request, response: Response) -> Response:
        site, delay = url_host(request.url), self.delay_for(request.url)
        if response.status in (429, 503):
            self._delay[site] = min(self.max_delay, delay * 2)
            wait = retry_after_seconds(response.headers)
            if wait is not None:
                loop = asyncio.get_running_loop()
                self._next_time[site] = max(
                    self._next_time.get(site, 0.0), loop.time() + min(wait, 5 * self.max_delay)
                )
        else:
            target = max(self.min_delay, min(self.max_delay, (delay + response.elapsed) / 2))
            if 200 <= response.status < 300 or target > delay:
                self._delay[site] = target
        return response
