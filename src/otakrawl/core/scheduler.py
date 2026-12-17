from __future__ import annotations

import heapq
import itertools
import logging
import time
from collections.abc import Callable
from urllib.parse import urlsplit

from .models import Request, canonicalize_url, url_host

log = logging.getLogger(__name__)

_Entry = tuple[int, int, Request]
#: (-priority, arrival order) of a site's first request: what sites are compared by.
_Key = tuple[int, int]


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
    Sites are kept in heaps (by their best request, and by the time a waiting
    site may be contacted), so taking a request costs about the same with ten
    sites or a hundred thousand.

    ``max_depth=None`` follows links at any depth. A request whose URL cannot be
    parsed is refused and counted in :attr:`invalid_urls`.
    """

    def __init__(
        self,
        max_depth: int | None = 3,
        allowed_domains: list[str] | None = None,
        max_pages: int | None = None,
    ) -> None:
        self._queues: dict[str, list[_Entry]] = {}
        # Every site with requests, by its best request (for next_request). Entries go
        # stale when a site's best request changes; they are skipped, not removed.
        self._heads: list[tuple[_Key, str]] = []
        # Sites that are not known to have to wait, by their best request (for next_ready).
        self._ready: list[tuple[_Key, str]] = []
        # Sites that had to wait, by the time they may be contacted again.
        self._waiting: list[tuple[float, int, str]] = []
        self._wait_until: dict[str, tuple[float, int]] = {}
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
        too_deep = self.max_depth is not None and request.depth > self.max_depth
        if too_deep or not domain_ok:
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

    @staticmethod
    def _key(queue: list[_Entry]) -> _Key:
        return queue[0][0], queue[0][1]

    def _push(self, request: Request) -> None:
        site = url_host(request.url)
        queue = self._queues.setdefault(site, [])
        entry = (-request.priority, next(self._counter), request)
        heapq.heappush(queue, entry)
        self._size += 1
        if queue[0] is entry:  # a new best request for this site
            self._reindex(site)

    def _pop(self, site: str) -> Request:
        queue = self._queues[site]
        request = heapq.heappop(queue)[-1]
        self._size -= 1
        if queue:
            self._reindex(site)
        else:
            del self._queues[site]
            self._wait_until.pop(site, None)
        return request

    def _reindex(self, site: str) -> None:
        """Index the site under its (new) best request; it is asked again whether it must wait."""
        key = self._key(self._queues[site])
        self._wait_until.pop(site, None)
        heapq.heappush(self._heads, (key, site))
        heapq.heappush(self._ready, (key, site))
        self._compact()

    def _activate(self, site: str) -> None:
        """Make a waiting site a candidate again."""
        if self._wait_until.pop(site, None) is not None and site in self._queues:
            heapq.heappush(self._ready, (self._key(self._queues[site]), site))
            self._compact()

    def _defer(self, site: str, until: float) -> None:
        stamp = (until, next(self._counter))
        self._wait_until[site] = stamp
        heapq.heappush(self._waiting, (*stamp, site))
        self._compact()

    def _current(self, key: _Key, site: str) -> bool:
        """Whether a heap entry still describes the site's best request."""
        queue = self._queues.get(site)
        return queue is not None and self._key(queue) == key

    def _compact(self) -> None:
        """Rebuild heaps that hold mostly stale entries, so memory stays in line with the queue."""
        limit = 2 * len(self._queues) + 64
        if len(self._heads) > limit:
            self._heads = [(self._key(q), site) for site, q in self._queues.items()]
            heapq.heapify(self._heads)
        if len(self._ready) > limit:
            self._ready = [
                (self._key(q), site) for site, q in self._queues.items() if site not in self._wait_until
            ]
            heapq.heapify(self._ready)
        if len(self._waiting) > limit:
            self._waiting = [(*stamp, site) for site, stamp in self._wait_until.items()]
            heapq.heapify(self._waiting)

    def recheck(self, url: str) -> None:
        """Ask again about the site of ``url`` at the next :meth:`next_ready`.

        A site that had to wait is otherwise only asked again once its wait is
        over; call this when something that may shorten the wait happens, such
        as a request to that site finishing.
        """
        try:
            site = url_host(url)
        except ValueError:
            return
        self._activate(site)

    def next_request(self) -> Request | None:
        """Pop the next request, or ``None`` if the queue is empty."""
        while self._heads:
            key, site = self._heads[0]
            if self._current(key, site):
                return self._pop(site)
            heapq.heappop(self._heads)
        return None

    def next_ready(self, wait_for: Callable[[Request], float]) -> tuple[Request | None, float | None]:
        """Pop the best request whose site may be contacted now.

        ``wait_for(request)`` gives the seconds before ``request`` could start
        (zero or less: now). It is asked about the first request of a site;
        a site that must wait is not asked again until its wait is over (or
        :meth:`recheck` is called), unless every site waits.
        Returns ``(request, None)``; ``(None, seconds)`` when every site must
        wait, ``seconds`` being the shortest wait; ``(None, None)`` when the
        queue is empty.
        """
        now = time.monotonic()
        # Sites whose wait is over are candidates again.
        while self._waiting and self._waiting[0][0] <= now:
            until, seq, site = heapq.heappop(self._waiting)
            if self._wait_until.get(site) == (until, seq):
                self._activate(site)
        asked: dict[str, float] = {}
        while self._ready:
            key, site = self._ready[0]
            if site in self._wait_until or not self._current(key, site):
                heapq.heappop(self._ready)  # stale
                continue
            wait = wait_for(self._queues[site][0][-1])
            if wait <= 0:
                heapq.heappop(self._ready)
                return self._pop(site), None
            heapq.heappop(self._ready)
            self._defer(site, now + wait)
            asked[site] = wait
        # Every site waits. Ask the soonest again, so that the wait given is current.
        while self._waiting:
            until, seq, site = self._waiting[0]
            if self._wait_until.get(site) != (until, seq):
                heapq.heappop(self._waiting)  # stale
                continue
            if site in asked:
                return None, asked[site]
            heapq.heappop(self._waiting)
            del self._wait_until[site]
            wait = wait_for(self._queues[site][0][-1])
            if wait <= 0:
                return self._pop(site), None
            self._defer(site, now + wait)
            asked[site] = wait
        return None, None

    def __len__(self) -> int:
        return self._size
