"""otakrawl: an async web-crawling framework with adaptive selectors, LLM-ready Markdown
and optional Claude-powered extraction.

Optional pieces stay optional: ``anthropic`` (``otakrawl[ai]``) and ``playwright``
(``otakrawl[browser]``) are imported only when used.
"""

import logging

__version__ = "0.1.0"

from .core import Engine, Item, Request, Response, Scheduler, Spider, crawl
from .downloader import (
    AutoThrottleMiddleware,
    BaseMiddleware,
    BrowserFetcher,
    DefaultHeadersMiddleware,
    FetcherRouter,
    HttpCacheMiddleware,
    HttpFetcher,
    RedirectMiddleware,
    RetryMiddleware,
    RobotsTxtMiddleware,
)
from .exceptions import (
    ExtractionError,
    OtakrawlError,
    ResponseSkipped,
    SelectorNotFound,
    SourceError,
    TransientFetchError,
)
from .mapper import map_site
from .parsing import AdaptiveStore, Selector, SelectorList, structured_data, to_markdown
from .pipelines import CleanTextPipeline, DedupePipeline, JsonLinesPipeline, Pipeline

# A library must not configure logging; applications do.
logging.getLogger(__name__).addHandler(logging.NullHandler())

__all__ = [
    "AdaptiveStore",
    "AutoThrottleMiddleware",
    "BaseMiddleware",
    "BrowserFetcher",
    "CleanTextPipeline",
    "DedupePipeline",
    "DefaultHeadersMiddleware",
    "Engine",
    "ExtractionError",
    "FetcherRouter",
    "HttpCacheMiddleware",
    "HttpFetcher",
    "Item",
    "JsonLinesPipeline",
    "OtakrawlError",
    "Pipeline",
    "RedirectMiddleware",
    "Request",
    "Response",
    "ResponseSkipped",
    "RetryMiddleware",
    "RobotsTxtMiddleware",
    "Scheduler",
    "Selector",
    "SelectorList",
    "SelectorNotFound",
    "SourceError",
    "Spider",
    "TransientFetchError",
    "__version__",
    "crawl",
    "map_site",
    "structured_data",
    "to_markdown",
]
