from __future__ import annotations

import dataclasses
from urllib.parse import urljoin, urlsplit

from ...core.models import Request, Response, url_origin
from ...exceptions import ResponseSkipped
from .base import BaseMiddleware

#: Meta keys the downloader sets for one attempt at one URL. A redirect is a new URL:
#: carrying them over would, for instance, make the scheduler take it for a retry.
_PER_ATTEMPT_META = (
    "retry_times",
    "retry_delay",
    "cached",
    "escalated",
    "robots_blocked",
    "robots_unreachable",
    "content_signal",
    "crawl_delay",
)

#: Request headers that belong to the server they were meant for.
_CREDENTIALS = ("authorization", "cookie", "proxy-authorization")
#: Request headers that describe a body, dropped with it.
_BODY_HEADERS = ("content-type", "content-length", "content-encoding")


class RedirectMiddleware(BaseMiddleware):
    """Follow redirects one hop at a time, each through the scheduler like a new request.

    The engine's fetcher does not follow redirects itself. Each ``301``, ``302``,
    ``303``, ``307`` or ``308`` with a ``Location`` becomes a new request instead,
    which goes through every check a link would: ``allowed_domains``, the duplicate
    filter, robots.txt and the throttle of its own host. A redirect to another site,
    to a disallowed path or to a page already crawled is therefore not followed
    (the engine counts it as ``redirects_dropped``). Hops do not count against
    ``max_pages``: they are the same page at a new address.

    The new request keeps the callback, errback, depth, priority and meta, plus
    ``meta["redirect_times"]`` (hops so far) and ``meta["redirect_urls"]`` (the
    URLs that led to it). As browsers do, ``301`` and ``302`` turn a POST into a
    GET and ``303`` turns anything but HEAD into a GET, dropping the body; ``307``
    and ``308`` keep the method and body. ``Authorization`` and ``Cookie`` headers
    are dropped when the redirect leaves the origin.

    A redirect without a ``Location``, to a scheme other than http(s), or of a
    request with ``meta["dont_redirect"] = True`` goes to the callback as it is.
    More than ``max_redirects`` hops raise
    :class:`~otakrawl.exceptions.ResponseSkipped` (``skipped_too_many_redirects``).

    Pages fetched in the browser follow their redirects inside Chromium, unchecked.
    """

    CODES = frozenset({301, 302, 303, 307, 308})

    def __init__(self, max_redirects: int = 20) -> None:
        self.max_redirects = max_redirects

    async def process_response(self, request: Request, response: Response) -> Response | Request:
        if response.status not in self.CODES or request.meta.get("dont_redirect"):
            return response
        location = (response.header("location") or "").strip()
        if not location:
            return response
        url = urljoin(response.url, location)
        if urlsplit(url).scheme not in ("http", "https"):
            return response
        hops = request.meta.get("redirect_times") or 0
        if hops >= self.max_redirects:
            raise ResponseSkipped(request.url, "too_many_redirects", f"{hops} hops, last to {url}")

        method, body, headers = request.method.upper(), request.body, dict(request.headers)
        if (response.status == 303 and method != "HEAD") or (
            response.status in (301, 302) and method == "POST"
        ):
            method, body = "GET", None
            headers = {k: v for k, v in headers.items() if k.lower() not in _BODY_HEADERS}
        if url_origin(url) != url_origin(request.url):
            headers = {k: v for k, v in headers.items() if k.lower() not in _CREDENTIALS}

        meta = {k: v for k, v in request.meta.items() if k not in _PER_ATTEMPT_META}
        meta["redirect_times"] = hops + 1
        meta["redirect_urls"] = [*request.meta.get("redirect_urls", ()), request.url]
        return dataclasses.replace(
            request,
            url=url,
            method=method,
            body=body,
            headers=headers,
            meta=meta,
            # A retry is dont_filter only so that it reaches the URL that failed; its
            # redirect goes to a new URL, which must pass the duplicate filter.
            dont_filter=request.dont_filter and not request.meta.get("retry_times"),
        )
