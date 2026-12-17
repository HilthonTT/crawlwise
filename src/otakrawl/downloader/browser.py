from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ..core.models import Request, Response, url_origin
from ..exceptions import SelectorNotFound, TransientFetchError
from .base import BaseFetcher

log = logging.getLogger(__name__)

#: Chromium network errors that say something about the request, not the network:
#: trying again gives the same answer.
_PERMANENT_NET_ERRORS = (
    "net::ERR_ABORTED",  # e.g. the URL is a download
    "net::ERR_BLOCKED_BY_CLIENT",
    "net::ERR_INVALID_URL",
    "net::ERR_UNKNOWN_URL_SCHEME",
    "net::ERR_TOO_MANY_REDIRECTS",
)


def _from_playwright(exc: BaseException) -> bool:
    return type(exc).__module__.startswith("playwright")


def is_timeout(exc: BaseException) -> bool:
    """Whether ``exc`` is a timeout, Playwright's own or the built-in one."""
    return isinstance(exc, TimeoutError) or (_from_playwright(exc) and type(exc).__name__ == "TimeoutError")


def is_transient(exc: BaseException) -> bool:
    """Whether a Playwright error may pass on a retry: a timeout or a network failure."""
    if is_timeout(exc) or isinstance(exc, ConnectionError):
        return True
    if not _from_playwright(exc):
        return False  # our own bugs are never retried
    message = str(exc)
    return "net::ERR_" in message and not any(e in message for e in _PERMANENT_NET_ERRORS)


class BrowserFetcher(BaseFetcher):
    """Renders pages in headless Chromium through Playwright (optional dependency).

    Timeouts and network failures raise
    :class:`~otakrawl.exceptions.TransientFetchError`, which
    :class:`~otakrawl.downloader.middlewares.RetryMiddleware` retries.

    Args:
        headless: Hide the browser window.
        wait_selector: CSS selector that must appear before the page counts as ready.
            If it does not appear within ``selector_timeout_ms``, the fetch raises
            :class:`~otakrawl.exceptions.SelectorNotFound`, which is not retried.
        selector_timeout_ms: Longest wait for ``wait_selector``.
        block_resources: Skip images, media and fonts, which are never parsed.
        idle_timeout_ms: Longest wait for network traffic to settle after load.
        max_open_pages: Pages rendered at once; more fetches wait for a free one,
            so that many workers cannot open enough tabs to exhaust memory.

    The request's headers (``Authorization``, ``Cookie``...) are sent only with the
    requests the page makes to the request's own origin (the page itself, its
    same-site API calls), never to third-party scripts, images or trackers.
    Redirects of the page are followed inside Chromium, unchecked by the engine.

    If Chromium crashes or disconnects, the fetches it was rendering raise
    :class:`~otakrawl.exceptions.TransientFetchError` (so they are retried) and the next
    fetch launches a new browser.
    """

    def __init__(
        self,
        headless: bool = True,
        wait_selector: str | None = None,
        block_resources: bool = True,
        idle_timeout_ms: int = 10_000,
        max_open_pages: int = 4,
        selector_timeout_ms: int = 15_000,
    ) -> None:
        self.headless = headless
        self.wait_selector = wait_selector
        self.block_resources = block_resources
        self.idle_timeout_ms = idle_timeout_ms
        self.selector_timeout_ms = selector_timeout_ms
        if max_open_pages < 1:
            raise ValueError(f"max_open_pages must be at least 1, got {max_open_pages}")
        self.max_open_pages = max_open_pages
        self._pages = asyncio.Semaphore(max_open_pages)
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        # Several workers may need the browser at once; launch exactly one.
        self._start_lock = asyncio.Lock()

    async def _ensure_started(self) -> None:
        async with self._start_lock:
            if self._context is not None and not self._browser.is_connected():
                log.warning("Chromium has disconnected; launching a new browser")
                try:
                    await self.close()
                except Exception as exc:  # a dead browser seldom closes cleanly
                    log.debug("Closing the disconnected browser failed: %r", exc)
            if self._context is None:
                await self._start()

    async def _start(self) -> None:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise ImportError(
                'BrowserFetcher needs Playwright: pip install "otakrawl[browser]" '
                "&& playwright install chromium"
            ) from exc
        try:
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(headless=self.headless)
            self._context = await self._browser.new_context(
                viewport={"width": 1366, "height": 900}, locale="en-US"
            )
        except BaseException:
            # Without this, the next fetch would launch a second driver and leak the first.
            await self.close()
            raise

    async def fetch(self, request: Request) -> Response:
        if request.method.upper() != "GET":
            raise ValueError(f"BrowserFetcher only supports GET, got {request.method} for {request.url}")
        await self._ensure_started()
        async with self._pages:
            return await self._render(request)

    def _router(self, request: Request) -> Any:
        """Route handler: drops unneeded resources, adds the request's headers on its origin."""
        origin = url_origin(request.url)
        # Lower-cased, so that they replace the browser's own (header names ignore case).
        extra = {k.lower(): v for k, v in request.headers.items()}

        async def handle(route: Any) -> None:
            sub = route.request
            if self.block_resources and sub.resource_type in {"image", "media", "font"}:
                await route.abort()
            elif extra and url_origin(sub.url) == origin:
                await route.continue_(headers={**sub.headers, **extra})
            else:
                await route.continue_()

        return handle

    async def _render(self, request: Request) -> Response:
        start = time.perf_counter()
        # Kept, so that a crash is told apart even after another fetch has relaunched.
        browser, context = self._browser, self._context
        try:
            page = await context.new_page()
        except Exception as exc:
            raise self._failure(exc, request, browser) from exc
        try:
            if self.block_resources or request.headers:
                await page.route("**/*", self._router(request))
            try:
                pw_resp = await page.goto(request.url, wait_until="domcontentloaded")
                # "networkidle" never happens on pages with live updates; cap the wait.
                try:
                    await page.wait_for_load_state("networkidle", timeout=self.idle_timeout_ms)
                except Exception:  # Playwright TimeoutError: the page is usable anyway
                    pass
                if self.wait_selector:
                    try:
                        await page.wait_for_selector(self.wait_selector, timeout=self.selector_timeout_ms)
                    except Exception as exc:
                        # The page loaded but lacks the element: a retry would render it the same.
                        if is_timeout(exc) and browser.is_connected():
                            raise SelectorNotFound(request.url, self.wait_selector) from exc
                        raise
                html = await page.content()
            except SelectorNotFound:
                raise
            except Exception as exc:
                failure = self._failure(exc, request, browser)
                if failure is exc:
                    raise
                raise failure from exc
            # The body is the serialised DOM re-encoded as UTF-8, so the server's
            # charset and transfer headers no longer describe it.
            headers = {
                k: v
                for k, v in (pw_resp.headers if pw_resp else {}).items()
                if k.lower() not in {"content-type", "content-length", "content-encoding"}
            }
            headers["content-type"] = "text/html; charset=utf-8"
            return Response(
                url=page.url,
                status=pw_resp.status if pw_resp else 200,
                headers=headers,
                body=html.encode("utf-8"),
                request=request,
                elapsed=time.perf_counter() - start,
            )
        finally:
            try:
                await page.close()
            except Exception:
                if browser.is_connected():
                    raise  # with the browser gone, the page is gone too

    @staticmethod
    def _failure(exc: Exception, request: Request, browser: Any) -> Exception:
        """The error to raise for ``exc``: retryable when it may pass, ``exc`` itself if not."""
        if not browser.is_connected():  # Chromium crashed: the next fetch relaunches it
            return TransientFetchError(request.url, f"the browser disconnected ({type(exc).__name__}: {exc})")
        if is_transient(exc):  # RetryMiddleware tries again
            return TransientFetchError(request.url, f"{type(exc).__name__}: {exc}")
        return exc

    async def close(self) -> None:
        # Close whatever got started; a failed launch can leave only the driver.
        # Keep going if one step fails, so the browser process is never orphaned.
        objs = ((self._context, "close"), (self._browser, "close"), (self._pw, "stop"))
        self._pw = self._browser = self._context = None
        first_error: BaseException | None = None
        for obj, method in objs:
            if obj is None:
                continue
            try:
                await getattr(obj, method)()
            except Exception as exc:
                first_error = first_error or exc
        if first_error is not None:
            raise first_error
