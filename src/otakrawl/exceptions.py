from __future__ import annotations


class OtakrawlError(Exception):
    """Base class for every error raised on purpose by otakrawl."""


class ExtractionError(OtakrawlError):
    """Structured data could not be extracted from a page."""


class SourceError(OtakrawlError):
    """A data source (API) answered with an error or with something that is not JSON."""
