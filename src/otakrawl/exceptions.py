from __future__ import annotations


class OtakrawlError(Exception):
    """Base class for every error raised on purpose by otakrawl."""


class ExtractionError(OtakrawlError):
    """Structured data could not be extracted from a page."""


class SourceError(OtakrawlError):
    """A data source (API) answered with an error or with something that is not JSON."""


class TransientFetchError(OtakrawlError):
    """A fetch failed for a reason that may pass (a timeout, a dropped connection).

    Raised by fetchers whose own errors are not :class:`httpx.TransportError`,
    such as :class:`~otakrawl.downloader.BrowserFetcher`, so that
    :class:`~otakrawl.downloader.middlewares.RetryMiddleware` retries them. The
    original error is its ``__cause__``.
    """

    def __init__(self, url: str, detail: str) -> None:
        self.url = url
        super().__init__(f"fetching {url} failed: {detail}")


class ResponseSkipped(OtakrawlError):
    """A response was deliberately not downloaded in full.

    ``reason`` is ``"too_large"`` (over the fetcher's ``max_body_size``),
    ``"content_type"`` (a media type the fetcher was told not to download) or
    ``"too_many_redirects"`` (over ``RedirectMiddleware.max_redirects`` hops).
    """

    def __init__(self, url: str, reason: str, detail: str = "") -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"skipped {url}: {reason}" + (f" ({detail})" if detail else ""))
