from __future__ import annotations

import codecs
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

if TYPE_CHECKING:
    from ..parsing.selector import Selector, SelectorList

_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w.:-]+)""", re.IGNORECASE)


def get_header(headers: Mapping[str, str], name: str, default: str | None = None) -> str | None:
    """Value of header ``name`` in a plain dict, whatever the case of its key."""
    name = name.lower()
    return next((v for k, v in headers.items() if k.lower() == name), default)


def url_host(url: str) -> str:
    """Lower-cased ``host[:port]`` of ``url``: the key for per-server state such as delays."""
    return urlsplit(url).netloc.lower()


def url_origin(url: str) -> str:
    """Lower-cased ``scheme://host[:port]`` of ``url``: the scope of one robots.txt."""
    p = urlsplit(url)
    return f"{p.scheme.lower()}://{p.netloc.lower()}"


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

    ``callback`` receives the :class:`Response`. ``errback``, if set, receives what
    ended the request instead: a :class:`Response` with an error status (after the
    last retry, or a robots.txt block, flagged in ``meta``) or the exception of a
    failed fetch. It may yield items and requests like a callback. ``fetcher`` selects the downloader:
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
    errback: Callable[..., Any] | None = None

    @classmethod
    def post_json(cls, url: str, payload: Any, **kwargs: Any) -> Request:
        """Build a POST request with a JSON body (GraphQL and other JSON APIs)."""
        headers = {
            "Accept": "application/json",
            **kwargs.pop("headers", {}),
            "Content-Type": "application/json",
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
            errback=kwargs.pop("errback", self.errback),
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

    def header(self, name: str, default: str | None = None) -> str | None:
        """Value of a response header, matched case-insensitively."""
        return get_header(self.headers, name, default)

    @property
    def mime_type(self) -> str:
        """Media type from ``Content-Type``, lower-cased, without parameters (``""`` if absent)."""
        return (self.header("content-type") or "").split(";", 1)[0].strip().lower()

    @property
    def encoding(self) -> str:
        """Character set of the body.

        Same order of trust as browsers: the ``Content-Type`` header, then a
        ``<meta charset>`` in the first 2 KB, then UTF-8.
        """
        for source in (self.header("content-type") or "", self.body[:2048].decode("ascii", errors="ignore")):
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
        """A :class:`~otakrawl.parsing.Selector` over the page, built once."""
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
