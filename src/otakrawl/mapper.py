from __future__ import annotations

import asyncio
import gzip
import re
from fnmatch import fnmatchcase
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from lxml import etree

from .parsing.document import parse_html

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


async def _sitemap_urls(
    client: httpx.AsyncClient, slots: asyncio.Semaphore, sitemap_url: str, depth: int = 0
) -> set[str]:
    if depth > MAX_SITEMAP_DEPTH:
        return set()
    try:
        async with slots:
            r = await client.get(sitemap_url)
    except httpx.HTTPError:
        return set()
    if r.status_code != 200:
        return set()
    content = r.content
    if content[:2] == b"\x1f\x8b":  # gzip magic bytes (sitemap.xml.gz)
        try:
            content = gzip.decompress(content)
        except (OSError, EOFError):
            return set()
    try:
        root = etree.fromstring(content, parser=_XML_PARSER)
    except etree.XMLSyntaxError:
        return set()
    if root is None:
        return set()
    children = _texts(root, "//sm:sitemap/sm:loc/text()")
    urls: set[str] = set()
    for found in await asyncio.gather(*(_sitemap_urls(client, slots, c, depth + 1) for c in children)):
        urls |= found
    urls |= set(_texts(root, "//sm:url/sm:loc/text()"))
    return urls


async def map_site(
    url: str, include: list[str] | None = None, exclude: list[str] | None = None, limit: int = 5000
) -> list[str]:
    """Return up to ``limit`` sorted URLs of the site of ``url``.

    ``include``/``exclude`` are shell-style patterns matched case-sensitively
    on every OS (e.g. ``"*/blog/*"``); a URL is kept if any include pattern
    matches and no exclude pattern does.
    """
    p = urlsplit(url)
    base = f"{p.scheme}://{p.netloc}"
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        sitemaps = {base + "/sitemap.xml"}
        try:
            r = await client.get(base + "/robots.txt")
            if r.status_code == 200:  # a 404 page is HTML, not rules
                sitemaps |= set(re.findall(r"(?im)^\s*sitemap:\s*(\S+)", r.text))
        except httpx.HTTPError:
            pass
        urls: set[str] = set()
        slots = asyncio.Semaphore(MAX_CONCURRENT_SITEMAPS)
        for found in await asyncio.gather(*(_sitemap_urls(client, slots, sm) for sm in sitemaps)):
            urls |= found
        try:
            page = await client.get(url)
            tree = parse_html(page.text)
            urls |= {urljoin(str(page.url), h.strip()).split("#")[0] for h in tree.xpath("//a/@href")}
        except httpx.HTTPError:
            pass
    urls = {
        u
        for u in urls
        if urlsplit(u).scheme in ("http", "https") and _site(urlsplit(u).hostname) == _site(p.hostname)
    }
    if include:
        urls = {u for u in urls if any(fnmatchcase(u, pat) for pat in include)}
    if exclude:
        urls = {u for u in urls if not any(fnmatchcase(u, pat) for pat in exclude)}
    return sorted(urls)[:limit]
