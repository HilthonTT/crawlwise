from __future__ import annotations

import asyncio
from urllib import robotparser
from urllib.parse import urlsplit, urlunsplit

import httpx

from ...core.models import Request, Response
from .base import BaseMiddleware


def _site(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme.lower()}://{p.netloc.lower()}"


class RobotsTxtMiddleware(BaseMiddleware):
    """Skip URLs that robots.txt disallows, and expose the site's content signals.

    Disallowed requests get a synthetic 403 (the site is never contacted) and
    ``meta["robots_blocked"] = True``. ``Content-Signal`` lines (contentsignals.org,
    e.g. ``ai-train=no``) are put in ``meta["content_signal"]``.
    robots.txt is downloaded once per site, even with many concurrent workers.
    """

    def __init__(self, agent: str = "*") -> None:
        self.agent = agent
        self._cache: dict[str, robotparser.RobotFileParser] = {}
        self._signals: dict[str, dict[str, str]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def _parser_for(self, url: str) -> robotparser.RobotFileParser:
        site = _site(url)
        async with self._locks.setdefault(site, asyncio.Lock()):
            if site not in self._cache:
                self._cache[site] = await self._download(site)
        return self._cache[site]

    async def _download(self, site: str) -> robotparser.RobotFileParser:
        url = urlunsplit((*urlsplit(site)[:2], "/robots.txt", "", ""))
        rp = robotparser.RobotFileParser(url)
        # "*" is not a User-Agent; let httpx send its own then.
        headers = {"User-Agent": self.agent} if self.agent != "*" else {}
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=True, headers=headers) as client:
                r = await client.get(url)
            text = r.text if r.status_code == 200 else ""
        except httpx.HTTPError:
            text = ""  # unreachable robots.txt -> allow all, like most crawlers
        lines, self._signals[site] = self.normalize(text, self.agent)
        rp.parse(lines)
        return rp

    @staticmethod
    def normalize(text: str, agent: str = "*") -> tuple[list[str], dict[str, str]]:
        """Merge groups for the same agent (RFC 9309) and extract content signals.

        Returns the rule lines for :class:`urllib.robotparser.RobotFileParser`
        and the content signals that apply to ``agent``. Within a group,
        Allow/Disallow lines are ordered longest path first (Allow first on a
        tie), so that parsers that take the first match (Python < 3.14) pick the
        most specific rule, as RFC 9309 requires.
        """
        rules: dict[str, list[tuple[str, str]]] = {}
        other: list[str] = []
        # Signals per group kind: a group naming this agent overrides the "*" groups.
        signals: dict[bool, dict[str, str]] = {True: {}, False: {}}
        current: list[str] = []
        in_rules = False
        # Match the robotparser: "MyBot/1.0" is the product token "mybot".
        token = agent.split("/", 1)[0].strip().lower()
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (s.strip() for s in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                # A User-agent line after rules starts a new group.
                if in_rules:
                    current, in_rules = [], False
                current.append(value.lower())
            elif key == "content-signal":
                # Same agent matching as the robotparser: the product token appears in the line.
                own = any(a not in ("", "*") and a in token for a in current)
                if own or "*" in current:
                    for part in value.split(","):
                        if "=" in part:
                            k, v = (s.strip().lower() for s in part.split("=", 1))
                            signals[own][k] = v
            elif key in ("allow", "disallow", "crawl-delay", "request-rate") and current:
                in_rules = True
                for a in current:
                    rules.setdefault(a, []).append((key, value))
            elif key == "sitemap":
                other.append(f"sitemap: {value}")

        def order(rule: tuple[str, str]) -> tuple[int, int]:
            key, value = rule
            if key not in ("allow", "disallow"):
                return (0, 0)
            return (1, -len(value) * 2 - (key == "allow"))

        out = list(other)
        for a, group in rules.items():
            out += [f"user-agent: {a}", *(f"{k}: {v}" for k, v in sorted(group, key=order)), ""]
        return out, signals[True] or signals[False]

    def signals_for(self, url: str) -> dict[str, str]:
        """Content signals of the site of ``url`` (empty until its robots.txt was read)."""
        return self._signals.get(_site(url), {})

    async def process_request(self, request: Request) -> Response | None:
        rp = await self._parser_for(request.url)
        signals = self.signals_for(request.url)
        if signals:
            request.meta["content_signal"] = signals
        if rp.can_fetch(self.agent, request.url):
            return None
        request.meta["robots_blocked"] = True
        return Response(url=request.url, status=403, headers={}, body=b"", request=request)
