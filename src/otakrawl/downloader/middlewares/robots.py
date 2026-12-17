from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from urllib import robotparser
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx

from ...core.models import Request, Response, url_origin
from .base import BaseMiddleware
from .headers import DEFAULT_USER_AGENT

log = logging.getLogger(__name__)

#: RFC 9309 lets a crawler stop reading a robots.txt after its first 500 KiB.
MAX_ROBOTS_SIZE = 500 * 1024

#: Characters left as they are when paths are compared: RFC 3986 reserved characters.
#: Everything else (non-ASCII, spaces, a literal "%") is percent-encoded, on both sides.
_SAFE = "/:?#[]@!$&'()*+,;="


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


async def read_robots_txt(client: httpx.AsyncClient, url: str) -> tuple[int, str]:
    """Fetch a robots.txt: its status and, for a 200, its text (other statuses give ``""``).

    Only the first :data:`MAX_ROBOTS_SIZE` bytes are read, cut back to the last
    whole line; the text is decoded as UTF-8, as RFC 9309 asks.
    Raises :class:`httpx.HTTPError` when the file cannot be fetched.
    """
    async with client.stream("GET", url) as r:
        if r.status_code != 200:
            return r.status_code, ""
        body, cut = await read_capped(r, MAX_ROBOTS_SIZE)
    if cut:
        log.info("robots.txt at %s is over %d bytes: reading only the start", url, MAX_ROBOTS_SIZE)
        body = body[: body.rfind(b"\n") + 1]
    return 200, body.decode("utf-8-sig", errors="replace")


def _canon(path: str) -> str:
    """A path in one canonical percent-encoding, so that equal paths compare equal."""
    return quote(unquote(path), safe=_SAFE)


class _Rule:
    """One Allow or Disallow line, with ``*`` (any characters) and a final ``$`` (end)."""

    __slots__ = ("allow", "anchored", "length", "pieces")

    def __init__(self, allow: bool, path: str) -> None:
        self.allow = allow
        self.anchored = path.endswith("$")
        if self.anchored:
            path = path[:-1]
        # Split on the wildcards before decoding, so that an escaped "%2A" stays a literal "*".
        self.pieces = [_canon(piece) for piece in path.split("*")]
        #: How specific the rule is (RFC 9309: the match with the most octets wins).
        self.length = len("*".join(self.pieces)) + self.anchored

    def matches(self, target: str) -> bool:
        """Whether the canonical path-and-query ``target`` is covered by this rule.

        Plain string searches, never a regular expression: a rule full of ``*`` cannot
        make matching slow.
        """
        first, *rest = self.pieces
        if not rest:
            return target == first if self.anchored else target.startswith(first)
        if not target.startswith(first):
            return False
        pos = len(first)
        *middle, last = rest
        for piece in middle:
            found = target.find(piece, pos)
            if found < 0:
                return False
            pos = found + len(piece)
        if self.anchored:
            return len(target) - len(last) >= pos and target.endswith(last)
        return target.find(last, pos) >= 0


@dataclass
class _Group:
    rules: list[_Rule] = field(default_factory=list)
    crawl_delay: float | None = None
    request_rate: robotparser.RequestRate | None = None


class RobotRules:
    """The rules of one robots.txt, read as RFC 9309 says on every Python version.

    ``*`` in a path matches any characters and a final ``$`` the end of the URL;
    the most specific (longest) matching rule decides, and Allow wins a tie.
    :mod:`urllib.robotparser` only learned wildcards and longest match in Python
    3.14. The methods have the names and arguments of
    :class:`urllib.robotparser.RobotFileParser`'s: :meth:`can_fetch`,
    :meth:`crawl_delay` and :meth:`request_rate`.

    The group for an agent is the one whose name appears in the agent's product
    token (``"MyBot/1.0"`` is ``mybot``), as with the standard library, else the ``*`` group.
    """

    def __init__(
        self, groups: dict[str, list[tuple[str, str]]] | None = None, sitemaps: list[str] | None = None
    ) -> None:
        self._groups: dict[str, _Group] = {}
        for agent, lines in (groups or {}).items():
            group = self._groups[agent] = _Group()
            for key, value in lines:
                if key in ("allow", "disallow"):
                    if value:  # an empty path is no rule
                        group.rules.append(_Rule(key == "allow", value))
                elif key == "crawl-delay":
                    try:
                        group.crawl_delay = float(value)
                    except ValueError:
                        pass
                elif key == "request-rate":
                    requests, _, seconds = value.partition("/")
                    try:
                        group.request_rate = robotparser.RequestRate(int(requests), int(seconds))
                    except ValueError:
                        pass
        #: The URLs of the ``Sitemap:`` lines.
        self.sitemaps: list[str] = list(sitemaps or [])

    @classmethod
    def parse(cls, text: str) -> RobotRules:
        """Rules of the robots.txt ``text``."""
        groups, sitemaps, _ = _scan(text)
        return cls(groups, sitemaps)

    @classmethod
    def disallow_all(cls) -> RobotRules:
        """Rules that allow nothing (but robots.txt itself), for a robots.txt that cannot be read."""
        return cls({"*": [("disallow", "/")]})

    def _group(self, agent: str) -> _Group | None:
        token = _token(agent)
        own = [g for name, g in self._groups.items() if name not in ("", "*") and name in token]
        if own:
            if len(own) == 1:
                return own[0]
            merged = _Group([r for g in own for r in g.rules])
            merged.crawl_delay = next((g.crawl_delay for g in own if g.crawl_delay is not None), None)
            merged.request_rate = next((g.request_rate for g in own if g.request_rate is not None), None)
            return merged
        return self._groups.get("*")

    def can_fetch(self, useragent: str, url: str) -> bool:
        """Whether ``useragent`` may fetch ``url``."""
        group = self._group(useragent)
        if group is None or not group.rules:
            return True
        parts = urlsplit(url)
        if parts.path == "/robots.txt":
            return True  # RFC 9309: always allowed
        target = _canon(parts.path or "/") + ("?" + _canon(parts.query) if parts.query else "")
        best: _Rule | None = None
        for rule in group.rules:
            if (
                best is None or rule.length > best.length or (rule.length == best.length and rule.allow)
            ) and (rule.matches(target)):
                best = rule
        return best is None or best.allow

    def crawl_delay(self, useragent: str) -> float | None:
        """The ``Crawl-delay`` of the agent's group, in seconds."""
        group = self._group(useragent)
        return group.crawl_delay if group is not None else None

    def request_rate(self, useragent: str) -> robotparser.RequestRate | None:
        """The ``Request-rate`` (requests per seconds) of the agent's group."""
        group = self._group(useragent)
        return group.request_rate if group is not None else None


def _token(agent: str) -> str:
    """The product token of a User-Agent: ``"MyBot/1.0 (+url)"`` is ``mybot``."""
    return agent.split("/", 1)[0].strip().lower()


def _scan(text: str, agent: str = "*") -> tuple[dict[str, list[tuple[str, str]]], list[str], dict[str, str]]:
    """Rule lines per (lower-cased) agent, groups for the same agent merged (RFC 9309);
    the sitemap URLs; and the content signals that apply to ``agent``."""
    rules: dict[str, list[tuple[str, str]]] = {}
    sitemaps: list[str] = []
    # Signals per group kind: a group naming this agent overrides the "*" groups.
    signals: dict[bool, dict[str, str]] = {True: {}, False: {}}
    current: list[str] = []
    in_rules = False
    token = _token(agent)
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
            # Same agent matching as for the rules: the product token contains the group's name.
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
        elif key == "sitemap" and value:
            sitemaps.append(value)
    return rules, sitemaps, signals[True] or signals[False]


@dataclass
class _Site:
    """What is known of one site's robots.txt."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rules: RobotRules | None = None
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
    over one shared connection pool and with the crawler's User-Agent. Only its
    first 500 KiB are read (RFC 9309). Rules are matched by :class:`RobotRules`:
    ``*`` and ``$`` wildcards and the longest match, on every Python version.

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
        max_sites: Sites whose robots.txt is remembered; beyond that, the least
            recently used are forgotten (and fetched again if needed).
    """

    def __init__(
        self,
        agent: str = "*",
        unreachable_retry: float = 300.0,
        max_age: float = 86400.0,
        robots_retries: int = 3,
        robots_retry_delay: float = 5.0,
        max_sites: int = 10_000,
    ) -> None:
        self.agent = agent
        self.unreachable_retry = unreachable_retry
        self.max_age = max_age
        self.robots_retries = robots_retries
        self.robots_retry_delay = robots_retry_delay
        self.max_sites = max_sites
        self._sites: OrderedDict[str, _Site] = OrderedDict()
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
        """The state of ``site``, created if needed; forgets the least recently used sites."""
        state = self._sites.get(site)
        if state is not None:
            self._sites.move_to_end(site)
            return state
        state = self._sites[site] = _Site()
        excess = len(self._sites) - self.max_sites
        if excess > 0:
            # Never forget a site in use: its lock or its retry schedule would be lost.
            idle = [s for s, st in self._sites.items() if not st.lock.locked() and st.retry_at is None]
            for old in idle[:excess]:
                del self._sites[old]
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
            status, text = await read_robots_txt(self._http(), url)
        except httpx.HTTPError as exc:
            self._failed(site, state, repr(exc))
            return
        if status == 429 or status >= 500:
            self._failed(site, state, f"HTTP {status}")
            return
        # 200: the rules; any other 4xx: no rules, allow all.
        groups, sitemaps, state.signals = _scan(text, self.agent)
        state.rules = RobotRules(groups, sitemaps)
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
        state.rules = RobotRules.disallow_all()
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
        most specific rule, as RFC 9309 requires. :class:`RobotRules` needs none
        of this, and also understands wildcards on every Python version.
        """
        rules, sitemaps, signals = _scan(text, agent)

        def order(rule: tuple[str, str]) -> tuple[int, int]:
            key, value = rule
            if key not in ("allow", "disallow"):
                return (0, 0)
            return (1, -len(value) * 2 - (key == "allow"))

        out = [f"sitemap: {s}" for s in sitemaps]
        for a, group in rules.items():
            out += [f"user-agent: {a}", *(f"{k}: {v}" for k, v in sorted(group, key=order)), ""]
        return out, signals

    def crawl_delay_for(self, rp: RobotRules | robotparser.RobotFileParser) -> float | None:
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
