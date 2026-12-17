from __future__ import annotations

import asyncio
import logging
import re
import zlib
from fnmatch import fnmatchcase
from typing import Any
from urllib import robotparser
from urllib.parse import urljoin, urlsplit

import httpx
from lxml import etree

from .core.models import canonicalize_url
from .downloader.middlewares import DEFAULT_USER_AGENT, RobotsTxtMiddleware
from .parsing.document import parse_html

log = logging.getLogger(__name__)

SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
#: Sitemap indexes may nest; stop following them beyond this depth.
MAX_SITEMAP_DEPTH = 3
#: Sitemap downloads in flight at once; an index can list thousands of sitemaps.
MAX_CONCURRENT_SITEMAPS = 4
#: Largest sitemap read, uncompressed: the 50 MB the sitemaps protocol allows.
MAX_SITEMAP_SIZE = 50 * 1024 * 1024
#: Largest start page read for links.
MAX_PAGE_SIZE = 10 * 1024 * 1024
#: Sitemaps come from the site being mapped: never resolve entities (no XXE, no entity bombs).
_XML_PARSER = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=False)
_HTML_TYPES = ("", "text/html", "application/xhtml+xml")


def _site(host: str | None) -> str:
    """``www.example.com`` and ``example.com`` count as the same site."""
    host = (host or "").lower()
    return host.removeprefix("www.")


def _locs(root: Any, entry: str) -> list[str]:
    """The ``<loc>`` of every ``<url>`` or ``<sitemap>`` entry, whatever the namespace.

    Elements are matched by local name: sitemaps in the wild use the 0.9 namespace,
    none at all, an ``https://`` variant of it or Google's old 0.84 one.
    """
    query = f"//*[local-name()='{entry}']/*[local-name()='loc']/text()"
    return [str(t).strip() for t in root.xpath(query)]


def _gunzip(data: bytes, limit: int) -> bytes | None:
    """Decompress a gzip file of at most ``limit`` bytes; ``None`` if damaged or larger."""
    inflater = zlib.decompressobj(wbits=31)  # 31: gzip header and trailer
    try:
        out = inflater.decompress(data, limit + 1)
    except zlib.error:
        return None
    if len(out) > limit or not inflater.eof:  # too large, or cut short
        return None
    return out


async def read_capped(response: httpx.Response, limit: int) -> tuple[bytes, bool]:
    """Read at most ``limit`` bytes of a streamed body; the flag is ``True`` if more was left."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        room = limit - size
        if len(chunk) > room:
            chunks.append(chunk[:room])
            return b"".join(chunks), True
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks), False


class _Pacer:
    """Spaces requests to the site by at least ``delay`` seconds."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def wait(self) -> None:
        if self.delay <= 0:
            return
        async with self._lock:
            loop = asyncio.get_running_loop()
            if (pause := self._next - loop.time()) > 0:
                await asyncio.sleep(pause)
            self._next = loop.time() + self.delay


class _Collector:
    """URLs kept so far; stops the mapping once ``limit`` of them are found.

    Filtering as URLs arrive keeps memory bounded by ``limit``, however large the
    site's sitemaps are.
    """

    def __init__(
        self,
        host: str | None,
        include: list[str] | None,
        exclude: list[str] | None,
        allowed: robotparser.RobotFileParser | None,
        agent: str,
        limit: int,
    ) -> None:
        self.site = _site(host)
        self.include = include
        self.exclude = exclude
        self.allowed = allowed
        self.agent = agent
        self.limit = limit
        self.urls: set[str] = set()

    @property
    def full(self) -> bool:
        return len(self.urls) >= self.limit

    def wants(self, url: str) -> bool:
        try:
            p = urlsplit(url)
            host = p.hostname
        except ValueError:  # e.g. an unclosed IPv6 bracket
            return False
        if p.scheme not in ("http", "https") or _site(host) != self.site:
            return False
        if self.include and not any(fnmatchcase(url, pat) for pat in self.include):
            return False
        if self.exclude and any(fnmatchcase(url, pat) for pat in self.exclude):
            return False
        return self.allowed is None or self.allowed.can_fetch(self.agent, url)

    def add(self, urls: list[str]) -> None:
        for url in urls:
            if self.full:
                return
            if self.wants(url):
                self.urls.add(url)


class _Sitemaps:
    """Reads sitemaps and the sitemap indexes that list them, each at most once."""

    def __init__(self, client: httpx.AsyncClient, pacer: _Pacer, found: _Collector) -> None:
        self.client = client
        self.pacer = pacer
        self.found = found
        self.slots = asyncio.Semaphore(MAX_CONCURRENT_SITEMAPS)
        #: Canonical URLs of the sitemaps fetched or being fetched: an index listing
        #: itself, or /sitemap.xml again, is not fetched twice.
        self.seen: set[str] = set()

    def _claim(self, url: str) -> bool:
        """Mark ``url`` as fetched; ``False`` if it already was (or is no URL)."""
        try:
            key = canonicalize_url(url)
        except ValueError:
            return False
        if key in self.seen:
            return False
        self.seen.add(key)
        return True

    async def _get(self, url: str) -> bytes | None:
        """The body of a sitemap, decompressed; ``None`` if it cannot be had."""
        try:
            async with self.slots:
                if self.found.full:  # filled while this one waited for a slot
                    return None
                await self.pacer.wait()
                async with self.client.stream("GET", url) as r:
                    if r.status_code != 200:
                        return None
                    # Read decoded: a Content-Encoding is undone as the bytes arrive, under the cap.
                    content, cut = await read_capped(r, MAX_SITEMAP_SIZE)
                    final = str(r.url)
        except httpx.HTTPError:
            return None
        if cut:
            log.warning("Sitemap %s is over %d bytes: skipped", url, MAX_SITEMAP_SIZE)
            return None
        self._claim(final)  # reached through a redirect: the target counts as fetched too
        if content[:2] == b"\x1f\x8b":  # gzip magic bytes (sitemap.xml.gz)
            unzipped = _gunzip(content, MAX_SITEMAP_SIZE)
            if unzipped is None:
                log.warning(
                    "Sitemap %s is damaged or over %d bytes uncompressed: skipped", url, MAX_SITEMAP_SIZE
                )
            return unzipped
        return content

    async def read(self, url: str, depth: int = 0, child: bool = False) -> None:
        """Collect the URLs of the sitemap at ``url``, following an index's sitemaps.

        A sitemap listed by an index (``child``) is read only on the site being mapped.
        """
        if depth > MAX_SITEMAP_DEPTH or self.found.full:
            return
        if child:
            try:
                host = urlsplit(url).hostname
            except ValueError:
                return
            if _site(host) != self.found.site:
                return
        if not self._claim(url):
            return
        content = await self._get(url)
        if not content:
            return
        try:
            root = etree.fromstring(content, parser=_XML_PARSER)
        except etree.XMLSyntaxError:
            return
        if root is None:
            return
        self.found.add(_locs(root, "url"))
        children = _locs(root, "sitemap")
        await asyncio.gather(*(self.read(c, depth + 1, child=True) for c in children))


async def _page_links(client: httpx.AsyncClient, url: str) -> list[str]:
    """The links of the HTML page at ``url`` (none if it is not a 2xx HTML page)."""
    async with client.stream("GET", url) as page:
        mime = page.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if not 200 <= page.status_code < 300 or mime not in _HTML_TYPES:
            return []
        body, _ = await read_capped(page, MAX_PAGE_SIZE)  # a cut page still has its first links
        final = str(page.url)
        encoding = page.charset_encoding or "utf-8"
    try:
        text = body.decode(encoding, errors="replace")
    except LookupError:
        text = body.decode("utf-8", errors="replace")
    links = []
    for href in parse_html(text).xpath("//a/@href"):
        try:
            links.append(urljoin(final, str(href).strip()).split("#")[0])
        except ValueError:  # a malformed link
            continue
    return links


async def map_site(
    url: str,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    limit: int = 5000,
    *,
    user_agent: str = DEFAULT_USER_AGENT,
    obey_robots: bool = True,
    delay: float = 0.25,
) -> list[str]:
    """Return up to ``limit`` sorted URLs of the site of ``url``.

    URLs come from the sitemaps (those robots.txt lists, and ``/sitemap.xml``)
    and from the links of the start page. ``include``/``exclude`` are
    shell-style patterns matched case-sensitively on every OS (e.g.
    ``"*/blog/*"``); a URL is kept if any include pattern matches and no
    exclude pattern does. Mapping stops once ``limit`` URLs are kept, so with a
    large site the result is the first ``limit`` found, not the alphabetically first.

    Like the crawler, it identifies itself with ``user_agent``, keeps only URLs
    robots.txt allows (``obey_robots``; a robots.txt that cannot be read allows
    nothing, as RFC 9309 asks), and spaces its requests by ``delay`` seconds or
    the site's ``Crawl-delay``, whichever is longer.

    Sitemaps are matched whatever their XML namespace, each is fetched once, those
    an index lists on another host are skipped, and none is read past 50 MB
    (uncompressed). Links are taken from the start page only if it is a 2xx HTML page.
    """
    p = urlsplit(url)
    base = f"{p.scheme}://{p.netloc}"
    headers = {"User-Agent": user_agent}
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers=headers) as client:
        sitemaps = {base + "/sitemap.xml"}
        robots_text = ""
        robots_ok = True
        try:
            r = await client.get(base + "/robots.txt")
            if r.status_code == 200:  # a 404 page is HTML, not rules
                robots_text = r.text
            elif r.status_code == 429 or r.status_code >= 500:
                robots_ok = False
        except httpx.HTTPError:
            robots_ok = False
        allowed: robotparser.RobotFileParser | None = None
        if obey_robots:
            if not robots_ok:
                log.warning("robots.txt of %s unreachable: nothing may be mapped", base)
                return []
            allowed = robotparser.RobotFileParser(base + "/robots.txt")
            allowed.parse(RobotsTxtMiddleware.normalize(robots_text, user_agent)[0])
            crawl_delay = allowed.crawl_delay(user_agent)
            if crawl_delay:
                delay = max(delay, float(crawl_delay))
        sitemaps |= set(re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots_text))

        found = _Collector(p.hostname, include, exclude, allowed, user_agent, limit)
        pacer = _Pacer(delay)
        reader = _Sitemaps(client, pacer, found)
        await asyncio.gather(*(reader.read(sm) for sm in sorted(sitemaps)))
        if not found.full and (allowed is None or allowed.can_fetch(user_agent, url)):
            try:
                await pacer.wait()
                found.add(await _page_links(client, url))
            except httpx.HTTPError:
                pass
    return sorted(found.urls)
