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


_DEFAULT_PORTS = {"http": "80", "https": "443"}
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
#: RFC 3986 unreserved characters: escaping them changes nothing, so they are decoded.
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def _netloc(scheme: str, netloc: str) -> str:
    """Lower-cased ``netloc`` without the scheme's default port (``:80`` for http) or an empty one."""
    netloc = netloc.lower()
    host, sep, port = netloc.rpartition(":")
    # "]" after the colon means it was inside an IPv6 literal, not before a port.
    if sep and "]" not in port and port in ("", _DEFAULT_PORTS.get(scheme.lower())):
        return host
    return netloc


def _normalize_escapes(path: str) -> str:
    """Decode escaped unreserved characters (``%7E`` -> ``~``) and upper-case the other escapes."""

    def fix(match: re.Match[str]) -> str:
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED else "%" + match.group(1).upper()

    return _ESCAPE.sub(fix, path)


def url_host(url: str) -> str:
    """Lower-cased ``host[:port]`` of ``url``: the key for per-server state such as delays.

    The scheme's default port is left out, so ``http://x.example:80/`` and
    ``http://x.example/`` share one host.
    """
    p = urlsplit(url)
    return _netloc(p.scheme, p.netloc)


def url_origin(url: str) -> str:
    """Lower-cased ``scheme://host[:port]`` of ``url``: the scope of one robots.txt."""
    p = urlsplit(url)
    return f"{p.scheme.lower()}://{_netloc(p.scheme, p.netloc)}"


def join_url(base: str, href: str) -> str:
    """``urljoin(base, href)``, checked: ``ValueError`` naming ``href`` if the result is malformed.

    ``urljoin`` raises a bare ``ValueError`` on some links found in the wild, such
    as an unclosed IPv6 bracket (``http://[oops/``), and passes others through.
    """
    try:
        url = urljoin(base, href)
        _ = urlsplit(url).port  # also checks the host and port
    except ValueError as exc:
        raise ValueError(f"cannot follow the malformed link {href!r} (from {base}): {exc}") from exc
    return url


def canonicalize_url(url: str) -> str:
    """Normalise a URL so that equivalent URLs compare equal.

    Sorts the query string, lower-cases scheme and host, drops the scheme's
    default port, decodes needlessly escaped characters in the path (``%7E``
    is ``~``) and upper-cases the other escapes, turns an empty path into
    ``/`` and drops the fragment (it never reaches the server).
    """
    parts = urlsplit(url)
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    scheme = parts.scheme.lower()
    path = _normalize_escapes(parts.path) or "/"
    return urlunsplit((scheme, _netloc(scheme, parts.netloc), path, query, ""))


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
        """Return a request for a link on this page, one level deeper.

        Raises ``ValueError`` (naming ``href``) if the link is malformed.
        """
        return Request(
            url=join_url(self.url, href),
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

    @property
    def is_html(self) -> bool:
        """Whether the body is an HTML page (or has no ``Content-Type`` to say otherwise)."""
        return self.mime_type in ("", "text/html", "application/xhtml+xml")

    def follow(self, href: str, callback: Callable[..., Any] | None = None, **kwargs: Any) -> Request:
        """Follow a link, resolved as a browser would: against the page's ``<base href>``
        if it is an HTML page that has one, else against the final URL (after redirects).

        Raises ``ValueError`` (naming ``href``) if the link is malformed."""
        try:
            # An absolute link needs no base: no reason to parse the page for one.
            relative = not urlsplit(href.strip()).scheme
        except ValueError:
            relative = False  # join_url below says what is wrong with it
        base = self.selector.base_url if relative and self.is_html else self.url
        return self.request.follow(join_url(base, href), callback=callback, **kwargs)


class Item(dict):
    """One scraped record: a ``dict`` that also allows ``item.field`` access."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc
