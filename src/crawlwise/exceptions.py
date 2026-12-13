from __future__ import annotations

class CrawlwiseError(Exception):
    """Base class for every error raised on purpose by crawlwise."""
    
class ExtractionError(CrawlwiseError):
    """Base class for every error raised on purpose by crawlwise."""
    
class SourceError(CrawlwiseError):
    """A data source (API) answered with an error or with something that is not JSON."""
