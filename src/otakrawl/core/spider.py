from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterable
from typing import Any

from .models import Item, Request, Response

log = logging.getLogger(__name__)


class Spider:
    """Where a crawl starts and how each page becomes items and new requests.

    A spider never downloads anything itself; the :class:`~otakrawl.core.engine.Engine` does.
    Callbacks may be sync or async, and may ``yield`` or ``return`` dicts,
    :class:`Item` objects and :class:`Request` objects (or lists of them).

    Class attributes:
        name: Used in logs.
        start_urls: URLs handled by :meth:`parse` when :meth:`start_requests` is not overridden.
            The default :meth:`parse` saves each page as Markdown and follows its links.
        allowed_domains: Domain whitelist (subdomains included); ``None`` allows all.
        custom_settings: Overrides for engine settings (``concurrency``, ``max_depth``, ``max_pages``).
        user_agent: Fixed User-Agent, e.g. ``"MyBot/1.0 (+https://me.example)"``; robots.txt
            rules for its product token apply. ``None`` sends otakrawl's own
            (:data:`~otakrawl.downloader.middlewares.DEFAULT_USER_AGENT`).
        rotate_user_agents: With no ``user_agent``, send a common desktop browser identity
            instead, picked per request. Off by default: use it only where a site allows it.
        site_delays: Minimum seconds between two requests to one host,
            e.g. ``{"api.jikan.moe": 1.2}``, to stay under a published rate limit.
        handle_statuses: Error statuses (400 and up) whose responses still go to the
            callback, e.g. ``frozenset({404})``. ``meta["handle_statuses"]`` adds more
            for one request. Others go to the request's ``errback``, if it has one.
    """

    name: str = "spider"
    # Mutable defaults are shared read-only templates: subclasses replace them, never mutate them.
    start_urls: list[str] = []
    allowed_domains: list[str] | None = None
    custom_settings: dict[str, Any] = {}
    user_agent: str | None = None
    rotate_user_agents: bool = False
    site_delays: dict[str, float] = {}
    handle_statuses: frozenset[int] = frozenset()

    def start_requests(self) -> Iterable[Request]:
        """Yield the first requests. Override for logins, POSTs or computed URLs."""
        for url in self.start_urls:
            yield Request(url=url, callback=self.parse)

    async def parse(self, response: Response) -> AsyncIterator[Item | Request]:
        """Default callback: one item per page, then every link on it.

        HTML pages give ``url``, ``status``, ``title`` and the main content as
        ``markdown``; JSON responses give the decoded body as ``data``; anything
        else gives only ``url``, ``status`` and ``content_type``. Links are followed
        with this callback; the scheduler drops those that break ``max_depth``,
        ``allowed_domains`` or ``max_pages``, and duplicates. Override for real scraping.
        """
        mime = response.mime_type
        item = Item(url=response.url, status=response.status)

        if mime == "application/json" or mime.endswith("+json"):
            try:
                item["data"] = response.json()
            except ValueError:
                item["content_type"] = mime
            yield item
            return

        if mime and mime not in ("text/html", "application/xhtml+xml"):
            item["content_type"] = mime
            yield item
            return

        from ..parsing import to_markdown  # deferred: parsing is optional for API crawls

        item["title"] = response.css("title").get()
        item["markdown"] = to_markdown(response.text, base_url=response.url)
        yield item

        for url in response.selector.links():
            try:
                yield response.follow(url)
            except ValueError as exc:  # one malformed link must not cost the rest of the page
                log.debug("%s", exc)
