from __future__ import annotations

import logging

from ..core.models import Request, Response, url_origin
from .base import BaseFetcher
from .browser import BrowserFetcher
from .http import HttpFetcher

log = logging.getLogger(__name__)


class FetcherRouter(BaseFetcher):
    """Chooses a fetcher per request and escalates to the browser when HTTP is not enough.

    Escalation happens only for GET requests whose response is an HTML page that
    looks like a bot-challenge (any 403, or a 503 that is a known challenge page)
    or a 2xx that is an empty JavaScript shell. API errors are not escalated: a
    browser would wrap the JSON in HTML. 429 and a plain 503 are not escalated:
    the polite answer is to slow down and try later (AutoThrottle and Retry do).
    Redirects (3xx) are never escalated: Chromium would follow them itself, past
    the checks the engine makes on every hop. If the browser fails, the HTTP
    response is kept.

    Args:
        http: Fetcher for ordinary requests; defaults to :class:`HttpFetcher`.
        browser: Fetcher for ``fetcher="browser"`` requests and escalation; defaults to
            :class:`BrowserFetcher`, created on first use.
        auto_escalate: Fetch blocked-looking pages again in the browser.
        max_failed_escalations: After this many escalations in a row to one origin
            that did not help (the browser failed, or was blocked too), that origin is
            no longer escalated, so a site that blocks browsers as well does not cost
            a render per page. A successful escalation resets the count. ``None``
            never gives up.
    """

    #: Lower-case text found in the bot-challenge pages of common protection services.
    CHALLENGE_MARKERS: tuple[str, ...] = (
        "cf-chl",  # Cloudflare
        "challenge-platform",
        "cf-browser-verification",
        "checking your browser",
        "just a moment...",
        "ddos-guard",
        "_incapsula_resource",  # Imperva
        "sucuri website firewall",
        "enable javascript and cookies to continue",
    )

    def __init__(
        self,
        http: BaseFetcher | None = None,
        browser: BaseFetcher | None = None,
        auto_escalate: bool = True,
        max_failed_escalations: int | None = 3,
    ) -> None:
        if max_failed_escalations is not None and max_failed_escalations < 1:
            raise ValueError(f"max_failed_escalations must be at least 1, got {max_failed_escalations}")
        self.http = http or HttpFetcher()
        self._browser = browser
        self.auto_escalate = auto_escalate
        self.max_failed_escalations = max_failed_escalations
        #: Escalations in a row that did not help, per origin.
        self._failed_escalations: dict[str, int] = {}

    def escalates_to(self, url: str) -> bool:
        """Whether a blocked page at ``url`` would still be fetched again in the browser."""
        if not self.auto_escalate:
            return False
        limit = self.max_failed_escalations
        return limit is None or self._failed_escalations.get(url_origin(url), 0) < limit

    def _escalation_failed(self, url: str) -> None:
        origin = url_origin(url)
        failures = self._failed_escalations.get(origin, 0) + 1
        self._failed_escalations[origin] = failures
        if failures == self.max_failed_escalations:
            log.warning(
                "The browser did not get past %s %d times in a row; no longer escalating it", origin, failures
            )

    @property
    def browser(self) -> BaseFetcher:
        """The browser fetcher, created on first use."""
        if self._browser is None:
            self._browser = BrowserFetcher()
        return self._browser

    @classmethod
    def looks_like_challenge(cls, resp: Response) -> bool:
        """Whether an HTML response is the challenge page of a bot-protection service."""
        if (resp.header("cf-mitigated") or "").lower() == "challenge":
            return True
        text = resp.text.lower()
        return any(marker in text for marker in cls.CHALLENGE_MARKERS)

    @classmethod
    def looks_empty(cls, resp: Response) -> bool:
        """Heuristic for 'blocked or needs JavaScript' (HTML pages only)."""
        if not resp.is_html:
            return False
        if resp.status == 403:
            return True
        if resp.status == 503:  # usually an overloaded server: Retry handles it
            return cls.looks_like_challenge(resp)
        if not 200 <= resp.status < 300:  # a redirect, or an error page with scripts
            return False
        text = resp.text.lower()
        return len(text) < 2_000 and ("<script" in text or "enable javascript" in text)

    async def fetch(self, request: Request) -> Response:
        if request.fetcher == "browser":
            return await self.browser.fetch(request)
        resp = await self.http.fetch(request)
        if request.method.upper() == "GET" and self.escalates_to(request.url) and self.looks_empty(resp):
            try:
                browser_resp = await self.browser.fetch(request)
            except ImportError as exc:
                # Playwright is missing: it will stay missing, so stop trying.
                log.warning("Disabling browser escalation: %s", exc)
                self.auto_escalate = False
            except Exception as exc:
                log.warning("Browser escalation failed for %s (%r); keeping HTTP response", request.url, exc)
                self._escalation_failed(request.url)
            else:
                if self.looks_empty(browser_resp):  # blocked in the browser too
                    self._escalation_failed(request.url)
                else:
                    self._failed_escalations.pop(url_origin(request.url), None)
                request.meta["escalated"] = True
                return browser_resp
        return resp

    async def close(self) -> None:
        """Close the HTTP client, and the browser if one was ever created."""
        try:
            await self.http.close()
        finally:
            if self._browser is not None:
                await self._browser.close()
