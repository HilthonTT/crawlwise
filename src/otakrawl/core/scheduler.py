from __future__ import annotations

import heapq
import itertools
from urllib.parse import urlsplit

from .models import Request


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
    Retries (``meta["retry_times"] > 0``) do not count against ``max_pages``:
    they are new attempts at a page already counted.
    """

    def __init__(
        self, max_depth: int = 3, allowed_domains: list[str] | None = None, max_pages: int | None = None
    ) -> None:
        self._heap: list[tuple[int, int, Request]] = []
        self._counter = itertools.count()
        self.dupes = DupeFilter()
        self.max_depth = max_depth
        # Hostnames from urlsplit are lower-case with no trailing dot; match that form.
        self.allowed_domains = (
            [d.strip().strip(".").lower() for d in allowed_domains] if allowed_domains else None
        )
        self.max_pages = max_pages
        self.scheduled = 0

    def _domain_ok(self, url: str) -> bool:
        if not self.allowed_domains:
            return True
        host = (urlsplit(url).hostname or "").rstrip(".")
        return any(host == d or host.endswith("." + d) for d in self.allowed_domains)

    def enqueue(self, request: Request) -> bool:
        """Queue a request; return ``False`` if a limit or the duplicate filter rejects it."""
        is_retry = (request.meta.get("retry_times") or 0) > 0
        if not is_retry and self.max_pages is not None and self.scheduled >= self.max_pages:
            return False
        if request.depth > self.max_depth or not self._domain_ok(request.url):
            return False
        # A retry has the fingerprint of the attempt that failed: the filter would drop it.
        if not is_retry and not self.dupes.allow(request):
            return False
        heapq.heappush(self._heap, (-request.priority, next(self._counter), request))
        if not is_retry:
            self.scheduled += 1
        return True

    def pending(self) -> list[Request]:
        """The queued requests in the order they would be served (the queue is unchanged)."""
        return [entry[-1] for entry in sorted(self._heap, key=lambda e: e[:2])]

    def restore(self, requests: list[Request], seen: set[str], scheduled: int) -> None:
        """Load a saved crawl: queue ``requests`` as they are, with the given filter state.

        The requests were counted and fingerprinted when they were first scheduled,
        so they bypass every limit and the duplicate filter here.
        """
        self.dupes.seen |= seen
        self.scheduled = scheduled
        for request in requests:
            heapq.heappush(self._heap, (-request.priority, next(self._counter), request))

    def next_request(self) -> Request | None:
        """Pop the next request, or ``None`` if the queue is empty."""
        return heapq.heappop(self._heap)[-1] if self._heap else None

    def __len__(self) -> int:
        return len(self._heap)
