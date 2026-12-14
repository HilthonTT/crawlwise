from __future__ import annotations

import logging

from ..core.models import Request, Response
from .base import BaseFetcher
from .browser import BrowserFetcher
from .http import HttpFetcher

log = logging.getLogger(__name__)


class FetcherRouter(BaseFetcher):
    """Chooses a fetcher per request and escalates to the browser when HTTP is not enough.

    Escalation happens only for GET requests whose response is an HTML page that
    looks like a bot-challenge (403/503) or an empty JavaScript shell. API errors
    are not escalated: a browser would wrap the JSON in HTML. 429 is not escalated:
    the polite answer is to slow down (AutoThrottle and Retry do). If the
    browser fails, the HTTP response is kept.
    """

    def __init__(
        self, http: BaseFetcher | None = None, browser: BaseFetcher | None = None, auto_escalate: bool = True
    ) -> None:
        self.http = http or HttpFetcher()
        self._browser = browser
        self.auto_escalate = auto_escalate

    @property
    def browser(self) -> BaseFetcher:
        """The browser fetcher, created on first use."""
        if self._browser is None:
            self._browser = BrowserFetcher()
        return self._browser

    @staticmethod
    def looks_empty(resp: Response) -> bool:
        """Heuristic for 'blocked or needs JavaScript' (HTML pages only)."""
        if resp.mime_type not in ("", "text/html", "application/xhtml+xml"):
            return False
        if resp.status in (403, 503):
            return True
        text = resp.text.lower()
        return len(text) < 2_000 and ("<script" in text or "enable javascript" in text)

    async def fetch(self, request: Request) -> Response:
        if request.fetcher == "browser":
            return await self.browser.fetch(request)
        resp = await self.http.fetch(request)
        if self.auto_escalate and request.method.upper() == "GET" and self.looks_empty(resp):
            try:
                browser_resp = await self.browser.fetch(request)
            except ImportError as exc:
                # Playwright is missing: it will stay missing, so stop trying.
                log.warning("Disabling browser escalation: %s", exc)
                self.auto_escalate = False
            except Exception as exc:
                log.warning("Browser escalation failed for %s (%r); keeping HTTP response", request.url, exc)
            else:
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
