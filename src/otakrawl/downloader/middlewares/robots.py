from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from urllib import robotparser
from urllib.parse import urlsplit, urlunsplit

import httpx

from ...core.models import Request, Response, url_origin
from .base import BaseMiddleware
from .headers import DEFAULT_USER_AGENT

log = logging.getLogger(__name__)


@dataclass
class _Site:
    """What is known of one site's robots.txt."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rules: robotparser.RobotFileParser | None = None
    signals: dict[str, str] = field(default_factory=dict)
    #: Loop time at which robots.txt is fetched again.
    expires: float = 0.0
    #: Disallowed because robots.txt could not be read, retries used up.
    unreachable: bool = False
    #: Failed attempts in a row to read robots.txt.
    failures: int = 0
    #: While requests are held back after a failure: loop time of the next attempt.
    retry_at: float | None = None


class RobotsTxtMiddleware(BaseMiddleware):
    """Skip URLs that robots.txt disallows, and expose the site's content signals.

    Disallowed requests get a synthetic 403 (the site is never contacted) and
    ``meta["robots_blocked"] = True``. ``Content-Signal`` lines (contentsignals.org,
    e.g. ``ai-train=no``) are put in ``meta["content_signal"]``.
    robots.txt is downloaded once per site, even with many concurrent workers,
    over one shared connection pool and with the crawler's User-Agent.

    The ``Crawl-delay`` (or ``Request-rate``) for the agent is put in
    ``meta["crawl_delay"]`` in seconds (``None`` without one);
    :class:`AutoThrottleMiddleware` then never contacts that host more often.

    Availability follows RFC 9309: a robots.txt answering 4xx (other than 429)
    means there are no rules, so everything is allowed. A 5xx, a 429 or a network
    error may pass: requests to that site are held back (through :meth:`ready_in`,
    so workers serve other sites meanwhile) and robots.txt is asked for again
    after ``robots_retry_delay`` seconds, doubling each time, up to
    ``robots_retries`` times. If it still cannot be read, the site cannot say
    what it allows, so everything is disallowed (with
    ``meta["robots_unreachable"] = True``) and robots.txt is asked for again after
    ``unreachable_retry`` seconds. A robots.txt that was read is asked for again
    after ``max_age`` seconds (RFC 9309 asks for no more than 24 hours), so a long
    crawl follows rules that change while it runs; if that fails for a passing
    reason, the copy already read stays in use during the retries.

    Args:
        agent: User-Agent whose rules apply. ``"*"`` follows only the ``*`` group.
        unreachable_retry: Seconds before re-fetching a robots.txt that could not be read.
        max_age: Seconds a robots.txt that was read is trusted before it is fetched again.
        robots_retries: Times robots.txt is asked for again after a passing failure
            before the site is disallowed; ``0`` disallows it at once.
        robots_retry_delay: Seconds before the first of those retries.
    """

    def __init__(
        self,
        agent: str = "*",
        unreachable_retry: float = 300.0,
        max_age: float = 86400.0,
        robots_retries: int = 3,
        robots_retry_delay: float = 5.0,
    ) -> None:
        self.agent = agent
        self.unreachable_retry = unreachable_retry
        self.max_age = max_age
        self.robots_retries = robots_retries
        self.robots_retry_delay = robots_retry_delay
        self._sites: dict[str, _Site] = {}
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

    def _state(self, site: str) -> _Site:
        """The state of ``site``, created if needed."""
        state = self._sites.get(site)
        if state is None:
            state = self._sites[site] = _Site()
        return state

    def ready_in(self, request: Request) -> float:
        """Seconds before robots.txt of the request's site is asked for again, while
        requests to it are held back after a failure; else ``0``."""
        state = self._sites.get(url_origin(request.url))
        if state is None or state.retry_at is None or self._stale_copy(state):
            return 0.0
        return state.retry_at - asyncio.get_running_loop().time()

    @staticmethod
    def _stale_copy(state: _Site) -> bool:
        """Whether rules read earlier stand in while robots.txt cannot be read again."""
        return state.rules is not None and not state.unreachable

    async def _site_for(self, url: str) -> _Site:
        """The state of the site of ``url`` with rules to apply, after any wait for a retry."""
        site = url_origin(url)
        loop = asyncio.get_running_loop()
        while True:
            state = self._state(site)
            async with state.lock:
                now = loop.time()
                if state.rules is not None and state.expires > now:
                    return state
                if state.retry_at is None or state.retry_at <= now:
                    await self._download(site, state)
                    if state.retry_at is None:  # read, or given up on
                        return state
                if self._stale_copy(state):
                    return state
                wait = (state.retry_at or now) - loop.time()
            # Outside the lock: the requests that wait for this site wake up together.
            await asyncio.sleep(max(wait, 0.0))

    async def _download(self, site: str, state: _Site) -> None:
        url = urlunsplit((*urlsplit(site)[:2], "/robots.txt", "", ""))
        try:
            r = await self._http().get(url)
        except httpx.HTTPError as exc:
            self._failed(site, state, repr(exc))
            return
        if r.status_code == 429 or r.status_code >= 500:
            self._failed(site, state, f"HTTP {r.status_code}")
            return
        text = r.text if r.status_code == 200 else ""  # other 4xx: no rules, allow all
        lines, state.signals = self.normalize(text, self.agent)
        rp = robotparser.RobotFileParser(url)
        rp.parse(lines)
        state.rules = rp
        state.unreachable, state.failures, state.retry_at = False, 0, None
        state.expires = asyncio.get_running_loop().time() + self.max_age

    def _failed(self, site: str, state: _Site, why: str) -> None:
        now = asyncio.get_running_loop().time()
        state.failures += 1
        if state.failures <= self.robots_retries:
            wait = self.robots_retry_delay * 2 ** (state.failures - 1)
            state.retry_at = now + wait
            log.info(
                "robots.txt of %s unreachable (%s): asking again in %.0f s (retry %d of %d)",
                site,
                why,
                wait,
                state.failures,
                self.robots_retries,
            )
            return
        log.warning("robots.txt of %s unreachable (%s): disallowing the site for now", site, why)
        rp = robotparser.RobotFileParser()
        rp.parse(["User-agent: *", "Disallow: /"])
        state.rules = rp
        state.signals = {}
        state.unreachable = True
        state.retry_at = None
        state.expires = now + self.unreachable_retry

    def is_unreachable(self, url: str) -> bool:
        """Whether the site of ``url`` is disallowed because its robots.txt could not be read."""
        state = self._sites.get(url_origin(url))
        return state is not None and state.unreachable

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

    def crawl_delay_for(self, rp: robotparser.RobotFileParser) -> float | None:
        """Seconds between two requests that ``rp`` asks of this agent, or ``None``.

        The larger of ``Crawl-delay`` and the interval of ``Request-rate`` (``n/s``).
        """
        delays: list[float] = []
        try:
            crawl_delay = rp.crawl_delay(self.agent)
            if crawl_delay is not None:
                delays.append(float(crawl_delay))
            rate = rp.request_rate(self.agent)
            if rate is not None and rate.requests > 0:
                delays.append(rate.seconds / rate.requests)
        except (TypeError, ValueError):  # a malformed value is no rule
            pass
        delays = [d for d in delays if d > 0 and d != float("inf")]
        return max(delays) if delays else None

    def signals_for(self, url: str) -> dict[str, str]:
        """Content signals of the site of ``url`` (empty until its robots.txt was read)."""
        state = self._sites.get(url_origin(url))
        return state.signals if state is not None else {}

    async def process_request(self, request: Request) -> Response | None:
        state = await self._site_for(request.url)
        rules = state.rules
        assert rules is not None  # _site_for returns only a site with rules
        if state.signals:
            request.meta["content_signal"] = state.signals
        if rules.can_fetch(self.agent, request.url):
            request.meta["crawl_delay"] = self.crawl_delay_for(rules)
            return None
        request.meta["robots_blocked"] = True
        if state.unreachable:
            request.meta["robots_unreachable"] = True
        return Response(url=request.url, status=403, headers={}, body=b"", request=request)
