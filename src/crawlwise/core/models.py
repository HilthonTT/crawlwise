from __future__ import annotations

import codecs
import hashlib
import json
import re

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

if TYPE_CHECKING:
    from ..parsing.selector import Selector, SelectorList
    
_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w.:-]+)""", re.IGNORECASE)

def canonicalize_url(url: str) -> str:
    """Normalise a URL so that equivalent URLs compare equal.

    Sorts the query string, lower-cases scheme and host, turns an empty path
    into ``/`` and drops the fragment (it never reaches the server).
    """
    parts = urlsplit(url)
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", query, ""))

@dataclass
class Request:
    """A URL to fetch and the callback that will parse the result.

    ``callback`` receives the :class:`Response`. ``fetcher`` selects the downloader:
    ``"http"`` (fast, no JavaScript) or ``"browser"`` (Playwright). ``meta`` carries
    data between callbacks.
    """
    
    url: str
    callback: Callable[..., Any] | None = None
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    priority: int = 0
    depth: int = 0
    dont_filter: bool = False
    fetcher: str = "http"
    
    @classmethod
    def post_json(cls, url: str, payload: Any, **kwargs: Any) -> Request:
        """Build a POST request with a JSON body (GraphQL and other JSON APIs)."""
        headers = {
            "Accept": "application/json",
            **kwargs.pop("headers", {}),
            "Content-Type": "application/json"
        }
        # Sorted keys keep the body, and so the duplicate-filter fingerprint, stable.
        body = json.dumps(payload, sort_keys=True).encode("utf-8")
        return cls(url, method="POST", headers=headers, body=body, **kwargs)
    
    @property
    def fingerprint(self) -> str:
        """SHA-1 of method, canonical URL and body; equal fingerprints are duplicates."""
        raw = self.method.upper().encode() + canonicalize_url(self.url).encode() + (self.body or b"")
        return hashlib.sha1(raw).hexdigest()

    def follow(self, href: str, callback: Callable[..., Any] | None = None, **kwargs: Any) -> Request:
        """Return a request for a link on this page, one level deeper."""
        return Request(
            url=urljoin(self.url, href),
            callback=callback or self.callback,
            depth=self.depth + 1,
            fetcher=kwargs.pop("fetcher", self.fetcher),
            **kwargs,
        )
        
@dataclass
class Response:
    """What a fetcher returned for a :class:`Request`."""

    url: str
    status: int
    headers: dict[str, str]
    body: bytes
    request: Request
    elapsed: float = 0.0
    
    @property
    def encoding(self) -> str:
        """Character set of the body.

        Same order of trust as browsers: the ``Content-Type`` header, then a
        ``<meta charset>`` in the first 2 KB, then UTF-8.
        """
        ctype = next((v for k, v in self.headers.items() if k.lower() == "content-type"), "")
        for source in (ctype, self.body[:2048].decode("ascii", errors="ignore")):
            match = _CHARSET.search(source)
            if match:
                try:
                    return codecs.lookup(match.group(1)).name
                except LookupError:
                    pass
        return "utf-8"
    
    @cached_property
    def text(self) -> str:
        """The body decoded with :attr:`encoding` (bad bytes are replaced, never raised)."""
        return self.body.decode(self.encoding, errors="replace")

    def json(self) -> Any:
        """Parse the body as JSON."""
        return json.loads(self.text)
    
    @cached_property
    def selector(self) -> Selector:
        """A :class:`~crawlwise.parsing.Selector` over the page, built once."""
        from ..parsing.selector import Selector  # deferred: parsing is optional for API crawls

        return Selector(self.text, url=self.url)

    def css(self, query: str, **kwargs: Any) -> SelectorList:
        """Shortcut for ``response.selector.css(...)``."""
        return self.selector.css(query, **kwargs)

    def xpath(self, query: str, **kwargs: Any) -> SelectorList:
        """Shortcut for ``response.selector.xpath(...)``."""
        return self.selector.xpath(query, **kwargs)

    def follow(self, href: str, callback: Callable[..., Any] | None = None, **kwargs: Any) -> Request:
        """Follow a link, resolved against the final URL (after redirects)."""
        return self.request.follow(urljoin(self.url, href), callback=callback, **kwargs)
    
class Item(dict):
    """One scraped record: a ``dict`` that also allows ``item.field`` access."""
    
    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc
