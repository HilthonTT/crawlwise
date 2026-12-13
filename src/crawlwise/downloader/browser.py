from __future__ import annotations

import asyncio
import time
from typing import Any

from ..core.models import Request, Response
from ..downloader.base import BaseFetcher


class BrowserFetcher(BaseFetcher):
    """Renders pages in headless Chromium through Playwright (optional dependency).

    Args:
        headless: Hide the browser window.
        wait_selector: CSS selector that must appear before the page counts as ready.
        block_resources: Skip images, media and fonts, which are never parsed.
        idle_timeout_ms: Longest wait for network traffic to settle after load.
    """

    def __init__(
        self,
        headless: bool = True,
        wait_selector: str | None = None,
        block_resources: bool = True,
        idle_timeout_ms: int = 10_000,
    ) -> None:
        self.headless = headless
        self.wait_selector = wait_selector
        self.block_resources = block_resources
        self.idle_timeout_ms = idle_timeout_ms
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        # Several workers may need the browser at once; launch exactly one.
        self._start_lock = asyncio.Lock()

    async def _ensure_started(self) -> None:
        async with self._start_lock:
            if self._context is None:
                await self._start()

    async def _start(self) -> None:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise ImportError(
                'BrowserFetcher needs Playwright: pip install "crawlwise[browser]" '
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
            raise ValueError(
                f"BrowserFetcher only supports GET, got {request.method} for {request.url}"
            )
        await self._ensure_started()
        start = time.perf_counter()
        page = await self._context.new_page()
        try:
            if self.block_resources:
                await page.route(
                    "**/*",
                    lambda route: (
                        route.abort()
                        if route.request.resource_type in {"image", "media", "font"}
                        else route.continue_()
                    ),
                )
            if request.headers:
                await page.set_extra_http_headers(request.headers)
            pw_resp = await page.goto(request.url, wait_until="domcontentloaded")
            # "networkidle" never happens on pages with live updates; cap the wait.
            try:
                await page.wait_for_load_state("networkidle", timeout=self.idle_timeout_ms)
            except Exception:  # Playwright TimeoutError: the page is usable anyway
                pass
            if self.wait_selector:
                await page.wait_for_selector(self.wait_selector, timeout=15_000)
            html = await page.content()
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
            await page.close()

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
