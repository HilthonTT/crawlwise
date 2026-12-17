"""The site mapper: sitemaps in the wild, and what it refuses to read."""

from __future__ import annotations

import asyncio
import gzip
from collections import Counter
from typing import Any

import httpx
import pytest

from otakrawl import mapper


def _site(monkeypatch: pytest.MonkeyPatch, pages: dict[str, Any]) -> Counter[str]:
    """Serve ``pages`` (path -> httpx.Response or bytes); returns how often each path was asked for."""
    asked: Counter[str] = Counter()

    def handler(request: httpx.Request) -> httpx.Response:
        asked[str(request.url)] += 1
        page = pages.get(str(request.url))
        if page is None:
            return httpx.Response(404)
        return page if isinstance(page, httpx.Response) else httpx.Response(200, content=page)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        mapper.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    return asked


def _map(**kwargs: Any) -> list[str]:
    return asyncio.run(mapper.map_site("https://site.example/", delay=0, **kwargs))


@pytest.mark.parametrize(
    "xmlns",
    [
        "",
        ' xmlns="https://www.sitemaps.org/schemas/sitemap/0.9"',
        ' xmlns="http://www.google.com/schemas/sitemap/0.84"',
        ' xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"',
    ],
)
def test_sitemaps_are_read_whatever_their_namespace(monkeypatch: pytest.MonkeyPatch, xmlns: str) -> None:
    _site(
        monkeypatch,
        {
            "https://site.example/sitemap.xml": f"<sitemapindex{xmlns}><sitemap><loc>https://site.example/a.xml</loc></sitemap></sitemapindex>".encode(),
            "https://site.example/a.xml": f"<urlset{xmlns}><url><loc> https://site.example/p1 </loc></url></urlset>".encode(),
        },
    )
    assert _map() == ["https://site.example/p1"]


def test_each_sitemap_is_fetched_once_and_only_on_the_site(monkeypatch: pytest.MonkeyPatch) -> None:
    index = (
        b"<sitemapindex>"
        b"<sitemap><loc>https://site.example/sitemap.xml</loc></sitemap>"  # itself
        b"<sitemap><loc>https://site.example/idx.xml</loc></sitemap>"
        b"<sitemap><loc>https://site.example:443/a.xml</loc></sitemap>"
        b"<sitemap><loc>https://site.example/a.xml</loc></sitemap>"
        b"<sitemap><loc>https://evil.example/b.xml</loc></sitemap>"
        b"<sitemap><loc>http://[broken/c.xml</loc></sitemap>"
        b"</sitemapindex>"
    )
    asked = _site(
        monkeypatch,
        {
            "https://site.example/robots.txt": httpx.Response(
                200, text="Sitemap: https://site.example/idx.xml\n"
            ),
            "https://site.example/sitemap.xml": index,
            "https://site.example/idx.xml": index,
            "https://site.example/a.xml": b"<urlset><url><loc>https://site.example/p</loc></url></urlset>",
            "https://evil.example/b.xml": b"<urlset><url><loc>https://site.example/q</loc></url></urlset>",
        },
    )
    assert _map() == ["https://site.example/p"]
    assert asked["https://site.example/sitemap.xml"] == 1 and asked["https://site.example/idx.xml"] == 1
    assert asked["https://site.example/a.xml"] == 1
    assert "https://evil.example/b.xml" not in asked


def test_oversized_sitemaps_and_gzip_bombs_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mapper, "MAX_SITEMAP_SIZE", 10_000)
    urlset = b"<urlset><url><loc>https://site.example/%s</loc></url>" + b" " * 20_000 + b"</urlset>"
    _site(
        monkeypatch,
        {
            "https://site.example/robots.txt": httpx.Response(
                200,
                text="Sitemap: https://site.example/big.xml\nSitemap: https://site.example/bomb.xml.gz\nSitemap: https://site.example/ok.xml.gz\n",
            ),
            "https://site.example/big.xml": urlset.replace(b"%s", b"big"),
            "https://site.example/bomb.xml.gz": gzip.compress(urlset.replace(b"%s", b"bomb")),
            "https://site.example/ok.xml.gz": gzip.compress(
                b"<urlset><url><loc>https://site.example/ok</loc></url></urlset>"
            ),
        },
    )
    assert _map() == ["https://site.example/ok"]


@pytest.mark.parametrize(
    ("status", "content_type", "links"),
    [
        (200, "text/html; charset=utf-8", ["https://site.example/c"]),
        (200, "application/json", []),
        (200, "text/plain", []),
        (404, "text/html", []),
        (500, "text/html", []),
    ],
)
def test_start_page_links_come_only_from_html_pages(
    monkeypatch: pytest.MonkeyPatch, status: int, content_type: str, links: list[str]
) -> None:
    _site(
        monkeypatch,
        {
            "https://site.example/": httpx.Response(
                status, headers={"Content-Type": content_type}, content=b"<a href='/c#top'>c</a>"
            )
        },
    )
    assert _map() == links


def test_robots_wildcards_apply_to_mapped_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    _site(
        monkeypatch,
        {
            "https://site.example/robots.txt": httpx.Response(200, text="User-agent: *\nDisallow: /*.pdf$\n"),
            "https://site.example/sitemap.xml": b"<urlset><url><loc>https://site.example/a.pdf</loc></url>"
            b"<url><loc>https://site.example/a.html</loc></url></urlset>",
        },
    )
    assert _map() == ["https://site.example/a.html"]
