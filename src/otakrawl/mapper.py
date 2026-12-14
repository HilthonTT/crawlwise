from __future__ import annotations

import asyncio
import gzip
import logging
import re
from fnmatch import fnmatchcase
from typing import Any
from urllib import robotparser
from urllib.parse import urljoin, urlsplit

import httpx
from lxml import etree

from .downloader.middlewares import DEFAULT_USER_AGENT, RobotsTxtMiddleware
from .parsing.document import parse_html

log = logging.getLogger(__name__)

SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
#: Sitemap indexes may nest; stop following them beyond this depth.
MAX_SITEMAP_DEPTH = 3
#: Sitemap downloads in flight at once; an index can list thousands of sitemaps.
MAX_CONCURRENT_SITEMAPS = 4
#: Sitemaps come from the site being mapped: never resolve entities (no XXE, no entity bombs).
_XML_PARSER = etree.XMLParser(recover=True, resolve_entities=False, no_network=True)


def _site(host: str | None) -> str:
    """``www.example.com`` and ``example.com`` count as the same site."""
    host = (host or "").lower()
    return host.removeprefix("www.")


def _texts(root: Any, query: str) -> list[str]:
    """Stripped text results of a sitemap XPath query."""
    return [str(t).strip() for t in root.xpath(query, namespaces=SITEMAP_NS)]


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
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or _site(p.hostname) != self.site:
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


async def _sitemap_urls(
    client: httpx.AsyncClient,
    slots: asyncio.Semaphore,
    pacer: _Pacer,
    found: _Collector,
    sitemap_url: str,
    depth: int = 0,
) -> None:
    if depth > MAX_SITEMAP_DEPTH or found.full:
        return
    try:
        async with slots:
            if found.full:  # filled while this one waited for a slot
                return
            await pacer.wait()
            r = await client.get(sitemap_url)
    except httpx.HTTPError:
        return
    if r.status_code != 200:
        return
    content = r.content
    if content[:2] == b"\x1f\x8b":  # gzip magic bytes (sitemap.xml.gz)
        try:
            content = gzip.decompress(content)
        except (OSError, EOFError):
            return
    try:
        root = etree.fromstring(content, parser=_XML_PARSER)
    except etree.XMLSyntaxError:
        return
    if root is None:
        return
    found.add(_texts(root, "//sm:url/sm:loc/text()"))
    children = _texts(root, "//sm:sitemap/sm:loc/text()")
    await asyncio.gather(*(_sitemap_urls(client, slots, pacer, found, c, depth + 1) for c in children))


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
        slots = asyncio.Semaphore(MAX_CONCURRENT_SITEMAPS)
        pacer = _Pacer(delay)
        await asyncio.gather(*(_sitemap_urls(client, slots, pacer, found, sm) for sm in sorted(sitemaps)))
        if not found.full and (allowed is None or allowed.can_fetch(user_agent, url)):
            try:
                await pacer.wait()
                page = await client.get(url)
                tree = parse_html(page.text)
                found.add([urljoin(str(page.url), h.strip()).split("#")[0] for h in tree.xpath("//a/@href")])
            except httpx.HTTPError:
                pass
    return sorted(found.urls)
