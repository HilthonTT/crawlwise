from __future__ import annotations

import base64
import json
import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..parsing.markdown import to_markdown
from .extract import DEFAULT_MODEL, FALLBACK_BETA

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from anthropic.types.beta import BetaContentBlockParam, BetaMessageParam, BetaToolParam

log = logging.getLogger(__name__)

#: Runs in the page: tags each visible interactive element with data-crawlwise-idx.
#: Old numbers are wiped first, or a now-hidden element could share a number with
#: a new one and the click locator would match two elements.
INDEX_ELEMENTS_JS = r"""
() => {
  const sel = 'a[href], button, input, select, textarea, [role=button], [role=link], [onclick]';
  for (const old of document.querySelectorAll('[data-crawlwise-idx]')) {
    old.removeAttribute('data-crawlwise-idx');
  }
  const out = [];
  let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    const hidden = style.visibility === 'hidden' || style.display === 'none';
    if (r.width === 0 || r.height === 0 || hidden) continue;
    el.setAttribute('data-crawlwise-idx', String(i));
    const label = (el.innerText || el.value || el.placeholder || el.getAttribute('aria-label') ||
                   el.title || el.name || '').trim().replace(/\s+/g, ' ').slice(0, 80);
    out.push({i, tag: el.tagName.toLowerCase(), type: el.type || '', label,
              href: el.getAttribute('href') || ''});
    i += 1;
  }
  return out;
}
"""


def _tool(name: str, description: str, properties: dict[str, Any]) -> BetaToolParam:
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": list(properties),
            "properties": properties,
        },
    }


TOOLS: list[BetaToolParam] = [
    _tool(
        "navigate",
        "Open a URL in the current tab.",
        {"url": {"type": "string", "description": "Absolute URL"}},
    ),
    _tool(
        "click", "Click the element with this index from the element list.", {"index": {"type": "integer"}}
    ),
    _tool(
        "type_text",
        "Type text into the input with this index; optionally press Enter.",
        {"index": {"type": "integer"}, "text": {"type": "string"}, "press_enter": {"type": "boolean"}},
    ),
    _tool(
        "scroll",
        "Scroll the page up or down by one screen.",
        {"direction": {"type": "string", "enum": ["up", "down"]}},
    ),
    _tool("read_page", "Return the full page content as Markdown.", {}),
    _tool(
        "done",
        "Finish the task and return the final answer.",
        {"answer": {"type": "string"}, "success": {"type": "boolean"}},
    ),
]

SYSTEM_PROMPT = """You control a web browser to complete the user's task.
After every action you receive the current URL, a numbered list of the visible
interactive elements, and the start of the page text. Act with one tool call at a
time, using element numbers from the LATEST list only. Prefer read_page when you
need more text. When the task is complete (or impossible), call done with the answer."""

#: Caps that keep one page from flooding the context window.
MAX_ELEMENTS = 150
PREVIEW_CHARS = 3_000
READ_PAGE_CHARS = 40_000


class BrowserAgent:
    """Complete a natural-language task in a browser.

    Args:
        client: An ``AsyncAnthropic`` client; created from the environment if omitted.
        model: Claude model id.
        max_steps: Hard stop on model turns.
        headless: Hide the browser window.
        use_vision: Also send a screenshot each step (more tokens).
    """

    def __init__(
        self,
        client: AsyncAnthropic | None = None,
        model: str = DEFAULT_MODEL,
        max_steps: int = 25,
        headless: bool = True,
        use_vision: bool = False,
    ) -> None:
        if client is None:
            try:
                from anthropic import AsyncAnthropic
            except ImportError as exc:
                raise ImportError(
                    'BrowserAgent needs the Anthropic SDK: pip install "crawlwise[ai]"'
                ) from exc
            client = AsyncAnthropic()
        self.client = client
        self.model = model
        self.max_steps = max_steps
        self.headless = headless
        self.use_vision = use_vision
        self.page: Any = None

    async def observe(self) -> list[BetaContentBlockParam]:
        """Content blocks describing the current page state."""
        # A click or Enter can start a navigation after its wait already returned, and a
        # new tab starts out loading: wait for the page, and retry once if it navigated
        # away while the script ran ("Execution context was destroyed").
        await self.page.wait_for_load_state("domcontentloaded")
        try:
            elements = await self.page.evaluate(INDEX_ELEMENTS_JS)
        except Exception:
            await self.page.wait_for_load_state("domcontentloaded")
            elements = await self.page.evaluate(INDEX_ELEMENTS_JS)
        lines = [
            f"[{e['i']}] <{e['tag']}{' ' + e['type'] if e['type'] else ''}> {e['label']}"
            + (f" -> {e['href']}" if e["href"] else "")
            for e in elements[:MAX_ELEMENTS]
        ]
        preview = to_markdown(await self.page.content(), base_url=self.page.url)[:PREVIEW_CHARS]
        text = (
            f"URL: {self.page.url}\nTitle: {await self.page.title()}\n\n"
            "Interactive elements:\n" + "\n".join(lines) + f"\n\nPage preview:\n{preview}"
        )
        blocks: list[BetaContentBlockParam] = [{"type": "text", "text": text}]
        if self.use_vision:
            png = await self.page.screenshot(type="png")
            blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": base64.b64encode(png).decode(),
                    },
                }
            )
        return blocks

    async def act(self, name: str, args: dict[str, Any]) -> str:
        """Run one tool call and return a short text result for the model."""

        def nth(i: int) -> Any:
            return self.page.locator(f"[data-crawlwise-idx='{i}']")

        if name == "navigate":
            # Web pages only: never file:// (the local disk), chrome:// and the like.
            if urlsplit(args["url"]).scheme not in ("http", "https"):
                raise ValueError("Only http(s) URLs can be opened")
            await self.page.goto(args["url"], wait_until="domcontentloaded")
            return f"Opened {args['url']}"
        if name == "click":
            await nth(args["index"]).click(timeout=5_000)
            await self.page.wait_for_load_state("domcontentloaded")
            return f"Clicked element {args['index']}"
        if name == "type_text":
            await nth(args["index"]).fill(args["text"], timeout=5_000)
            if args["press_enter"]:
                await nth(args["index"]).press("Enter")
                await self.page.wait_for_load_state("domcontentloaded")
            return f"Typed into element {args['index']}"
        if name == "scroll":
            await self.page.mouse.wheel(0, 800 if args["direction"] == "down" else -800)
            return f"Scrolled {args['direction']}"
        if name == "read_page":
            md = to_markdown(await self.page.content(), base_url=self.page.url)
            suffix = "\n\n[...truncated]" if len(md) > READ_PAGE_CHARS else ""
            return md[:READ_PAGE_CHARS] + suffix
        raise ValueError(f"Unknown tool {name}")

    async def run(self, task: str, start_url: str = "about:blank") -> dict[str, Any]:
        """Run the agent; returns ``{"answer": str, "success": bool, "steps": int}``."""
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise ImportError(
                'BrowserAgent needs Playwright: pip install "crawlwise[browser]" '
                "&& playwright install chromium"
            ) from exc
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=self.headless)
            context = await browser.new_context()
            self.page = await context.new_page()
            # target="_blank" links open a new tab: follow it.
            context.on("page", lambda new_page: setattr(self, "page", new_page))
            try:
                if start_url != "about:blank":
                    await self.page.goto(start_url, wait_until="domcontentloaded")
                return await self._loop(task)
            finally:
                await browser.close()

    async def _loop(self, task: str) -> dict[str, Any]:
        intro: list[BetaContentBlockParam] = [{"type": "text", "text": f"Task: {task}"}]
        messages: list[BetaMessageParam] = [{"role": "user", "content": intro + await self.observe()}]
        for step in range(1, self.max_steps + 1):
            response = await self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                output_config={"effort": "medium"},
                messages=messages,
            )
            # The full assistant content (thinking + tool_use) goes back unchanged.
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason in ("refusal", "max_tokens"):
                return {"answer": f"Stopped: {response.stop_reason}", "success": False, "steps": step}
            calls = [b for b in response.content if b.type == "tool_use"]
            if not calls:
                text = "".join(b.text for b in response.content if b.type == "text")
                return {"answer": text, "success": True, "steps": step}
            # All results of one turn go back in ONE user message.
            results: list[BetaContentBlockParam] = []
            for call in calls:
                log.info("step %d: %s %s", step, call.name, json.dumps(call.input))
                if call.name == "done":
                    return {**call.input, "steps": step}
                try:
                    outcome = await self.act(call.name, call.input)
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": [{"type": "text", "text": outcome}],
                        }
                    )
                except Exception as exc:  # report failures to the model so it can adapt
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "is_error": True,
                            "content": f"Error: {exc}",
                        }
                    )
            messages.append({"role": "user", "content": results + await self.observe()})
        return {"answer": "Stopped: max_steps reached", "success": False, "steps": self.max_steps}
