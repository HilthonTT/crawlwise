from __future__ import annotations

import heapq
import itertools
import logging
from collections.abc import Callable
from urllib.parse import urlsplit

from .models import Request, canonicalize_url, url_host

log = logging.getLogger(__name__)

_Entry = tuple[int, int, Request]


class DupeFilter:
    """Remembers request fingerprints so a page is never scheduled twice."""

    def __init__(self) -> None:
        self.seen: set[str] = set()

    def allow(self, request: Request) -> bool:
        """Return ``True`` (and remember it) if the request is new."""
        if request.dont_filter:
            return True
        fp = request.fingerprint
        if fp in self.seen:
            return False
        self.seen.add(fp)
        return True


class Scheduler:
    """Priority queue with depth, domain and page-budget limits.

    Higher ``Request.priority`` is served first; equal priorities are FIFO.
    Retries (``meta["retry_times"] > 0``) and redirect hops (``meta["redirect_times"] > 0``)
    do not count against ``max_pages``: they are new attempts at a page already counted.

    Requests are kept in one queue per site (``host[:port]``), so that
    :meth:`next_ready` can skip a site that must not be contacted yet and serve
    the best request of another one, instead of making a worker wait in line.

    A request whose URL cannot be parsed is refused and counted in :attr:`invalid_urls`.
    """

    def __init__(
        self, max_depth: int = 3, allowed_domains: list[str] | None = None, max_pages: int | None = None
    ) -> None:
        self._queues: dict[str, list[_Entry]] = {}
        self._size = 0
        self._counter = itertools.count()
        self.dupes = DupeFilter()
        self.max_depth = max_depth
        # Hostnames from urlsplit are lower-case with no trailing dot; match that form.
        self.allowed_domains = (
            [d.strip().strip(".").lower() for d in allowed_domains] if allowed_domains else None
        )
        self.max_pages = max_pages
        self.scheduled = 0
        #: Requests refused because their URL could not be parsed.
        self.invalid_urls = 0

    def _domain_ok(self, url: str) -> bool:
        if not self.allowed_domains:
            return True
        host = (urlsplit(url).hostname or "").rstrip(".")
        return any(host == d or host.endswith("." + d) for d in self.allowed_domains)

    def enqueue(self, request: Request) -> bool:
        """Queue a request; return ``False`` if a limit or the duplicate filter rejects it."""
        is_retry = (request.meta.get("retry_times") or 0) > 0
        counted = not is_retry and not request.meta.get("redirect_times")
        if counted and self.max_pages is not None and self.scheduled >= self.max_pages:
            return False
        try:
            # Everything below needs a parseable URL: refuse it here rather than fail later.
            url_host(request.url)
            canonicalize_url(request.url)
            _ = urlsplit(request.url).port  # a port that is not a number
            domain_ok = self._domain_ok(request.url)
        except ValueError as exc:
            self.invalid_urls += 1
            log.warning("Dropping a request with a malformed URL %r: %s", request.url, exc)
            return False
        if request.depth > self.max_depth or not domain_ok:
            return False
        # A retry has the fingerprint of the attempt that failed: the filter would drop it.
        # A redirect hop has a new one, and must pass: a page already crawled is not fetched again.
        if not is_retry and not self.dupes.allow(request):
            return False
        self._push(request)
        if counted:
            self.scheduled += 1
        return True

    def pending(self) -> list[Request]:
        """The queued requests in the order they would be served (the queue is unchanged)."""
        entries = [e for queue in self._queues.values() for e in queue]
        return [entry[-1] for entry in sorted(entries, key=lambda e: e[:2])]

    def restore(self, requests: list[Request], seen: set[str], scheduled: int) -> None:
        """Load a saved crawl: queue ``requests`` as they are, with the given filter state.

        The requests were counted and fingerprinted when they were first scheduled,
        so they bypass every limit and the duplicate filter here.
        """
        self.dupes.seen |= seen
        self.scheduled = scheduled
        for request in requests:
            self._push(request)

    def _push(self, request: Request) -> None:
        queue = self._queues.setdefault(url_host(request.url), [])
        heapq.heappush(queue, (-request.priority, next(self._counter), request))
        self._size += 1

    def _pop(self, site: str) -> Request:
        queue = self._queues[site]
        request = heapq.heappop(queue)[-1]
        if not queue:
            del self._queues[site]
        self._size -= 1
        return request

    def next_request(self) -> Request | None:
        """Pop the next request, or ``None`` if the queue is empty."""
        if not self._queues:
            return None
        return self._pop(min(self._queues, key=lambda site: self._queues[site][0][:2]))

    def next_ready(self, wait_for: Callable[[Request], float]) -> tuple[Request | None, float | None]:
        """Pop the best request whose site may be contacted now.

        ``wait_for(request)`` gives the seconds before ``request`` could start
        (zero or less: now). It is asked about the first request of each site.
        Returns ``(request, None)``; ``(None, seconds)`` when every site must
        wait, ``seconds`` being the shortest wait; ``(None, None)`` when the
        queue is empty.
        """
        best: str | None = None
        soonest: float | None = None
        for site, queue in self._queues.items():
            wait = wait_for(queue[0][-1])
            if wait <= 0:
                if best is None or queue[0][:2] < self._queues[best][0][:2]:
                    best = site
            elif soonest is None or wait < soonest:
                soonest = wait
        if best is not None:
            return self._pop(best), None
        return None, soonest

    def __len__(self) -> int:
        return self._size
