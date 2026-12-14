from __future__ import annotations

import asyncio
import logging
from urllib import robotparser
from urllib.parse import urlsplit, urlunsplit

import httpx

from ...core.models import Request, Response, url_origin
from .base import BaseMiddleware
from .headers import DEFAULT_USER_AGENT

log = logging.getLogger(__name__)


class RobotsTxtMiddleware(BaseMiddleware):
    """Skip URLs that robots.txt disallows, and expose the site's content signals.

    Disallowed requests get a synthetic 403 (the site is never contacted) and
    ``meta["robots_blocked"] = True``. ``Content-Signal`` lines (contentsignals.org,
    e.g. ``ai-train=no``) are put in ``meta["content_signal"]``.
    robots.txt is downloaded once per site, even with many concurrent workers,
    over one shared connection pool and with the crawler's User-Agent.

    Availability follows RFC 9309: a robots.txt answering 4xx (other than 429)
    means there are no rules, so everything is allowed. A 5xx, a 429 or a network
    error means the site cannot say what it allows, so everything is disallowed
    (with ``meta["robots_unreachable"] = True``) and robots.txt is asked for again
    after ``unreachable_retry`` seconds.

    Args:
        agent: User-Agent whose rules apply. ``"*"`` follows only the ``*`` group.
        unreachable_retry: Seconds before re-fetching a robots.txt that could not be read.
    """

    def __init__(self, agent: str = "*", unreachable_retry: float = 300.0) -> None:
        self.agent = agent
        self.unreachable_retry = unreachable_retry
        self._cache: dict[str, robotparser.RobotFileParser] = {}
        #: Loop time at which an unreachable site's robots.txt is fetched again.
        self._expires: dict[str, float] = {}
        self._signals: dict[str, dict[str, str]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            # "*" is not a User-Agent: identify as otakrawl then.
            agent = self.agent if self.agent != "*" else DEFAULT_USER_AGENT
            # RFC 9309 asks crawlers to follow at least five redirects.
            self._client = httpx.AsyncClient(
                timeout=10, follow_redirects=True, max_redirects=5, headers={"User-Agent": agent}
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _parser_for(self, url: str) -> robotparser.RobotFileParser:
        site = url_origin(url)
        async with self._locks.setdefault(site, asyncio.Lock()):
            now = asyncio.get_running_loop().time()
            if site not in self._cache or self._expires.get(site, float("inf")) <= now:
                self._cache[site] = await self._download(site)
        return self._cache[site]

    async def _download(self, site: str) -> robotparser.RobotFileParser:
        url = urlunsplit((*urlsplit(site)[:2], "/robots.txt", "", ""))
        rp = robotparser.RobotFileParser(url)
        self._expires.pop(site, None)
        try:
            r = await self._http().get(url)
        except httpx.HTTPError as exc:
            return self._unreachable(site, rp, repr(exc))
        if r.status_code == 429 or r.status_code >= 500:
            return self._unreachable(site, rp, f"HTTP {r.status_code}")
        text = r.text if r.status_code == 200 else ""  # other 4xx: no rules, allow all
        lines, self._signals[site] = self.normalize(text, self.agent)
        rp.parse(lines)
        return rp

    def _unreachable(
        self, site: str, rp: robotparser.RobotFileParser, why: str
    ) -> robotparser.RobotFileParser:
        log.warning("robots.txt of %s unreachable (%s): disallowing the site for now", site, why)
        rp.parse(["User-agent: *", "Disallow: /"])
        self._signals[site] = {}
        self._expires[site] = asyncio.get_running_loop().time() + self.unreachable_retry
        return rp

    def is_unreachable(self, url: str) -> bool:
        """Whether the site of ``url`` is disallowed because its robots.txt could not be read."""
        return url_origin(url) in self._expires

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
        return self._signals.get(url_origin(url), {})

    async def process_request(self, request: Request) -> Response | None:
        rp = await self._parser_for(request.url)
        signals = self.signals_for(request.url)
        if signals:
            request.meta["content_signal"] = signals
        if rp.can_fetch(self.agent, request.url):
            return None
        request.meta["robots_blocked"] = True
        if self.is_unreachable(request.url):
            request.meta["robots_unreachable"] = True
        return Response(url=request.url, status=403, headers={}, body=b"", request=request)
