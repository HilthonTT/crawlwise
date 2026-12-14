from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any, Literal

from ..exceptions import ExtractionError
from ..parsing.markdown import to_markdown

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic

    from ..core.models import Response

DEFAULT_MODEL = "claude-opus-5-5"
Effort = Literal["low", "medium", "high", "xhigh", "max"]
#: Roughly 4 characters per token: ~100k tokens per chunk.
MAX_CHARS_PER_CHUNK = 400_000
#: Opt-in server-side refusal fallbacks; remove both to disable.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM_PROMPT = (
    "You extract structured data from web pages. Use only facts present "
    "in the page. Use null (or an empty list) when a value is absent."
)


def strictify(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``schema`` that meets structured-output rules.

    Every object gets ``additionalProperties: false`` and lists all its
    properties as ``required`` (optional fields are expressed with
    ``anyOf: [{...}, {"type": "null"}]``). The input is not modified.
    """
    s = copy.deepcopy(schema)

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "object":
            node["additionalProperties"] = False
            node["required"] = list(node.get("properties", {}).keys())
        for child in node.get("properties", {}).values():
            walk(child)
        walk(node.get("items"))
        for key in ("anyOf", "oneOf", "allOf"):
            for child in node.get(key, []):
                walk(child)
        for key in ("$defs", "definitions"):
            for child in node.get(key, {}).values():
                walk(child)

    walk(s)
    return s


def chunk(text: str, size: int = MAX_CHARS_PER_CHUNK) -> list[str]:
    """Split text on paragraph boundaries into chunks of at most ``size`` characters.

    Nothing is dropped; a single paragraph longer than ``size`` is cut into pieces.
    """
    if len(text) <= size:
        return [text]
    piece = size - 2  # room for the "\n\n" separator
    paras = [p[i : i + piece] for p in text.split("\n\n") for i in range(0, max(len(p), 1), piece)]
    chunks, current = [], ""
    for para in paras:
        if current and len(current) + len(para) + 2 > size:
            chunks.append(current)
            current = ""

        current += para + "\n\n"
    if current:
        chunks.append(current)
    return chunks


class AIExtractor:
    """Extract records matching a JSON Schema from HTML pages.

    Args:
        client: An ``AsyncAnthropic`` client; created from the environment if omitted.
        model: Claude model id.
        effort: ``"low"`` | ``"medium"`` | ``"high"`` | ... trades thoroughness for cost.
    """

    def __init__(
        self,
        client: AsyncAnthropic | None = None,
        model: str = DEFAULT_MODEL,
        effort: Effort = "medium",
    ) -> None:
        if client is None:
            try:
                from anthropic import AsyncAnthropic
            except ImportError as exc:
                raise ImportError('AIExtractor needs the Anthropic SDK: pip install "crawlwise[ai]"') from exc
            client = AsyncAnthropic()
        self.client = client
        self.model = model
        self.effort = effort

    async def _extract_chunk(
        self, markdown: str, schema: dict[str, Any], prompt: str, url: str
    ) -> dict[str, Any]:
        response = await self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            output_config={
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": strictify(schema)},
            },
            system=SYSTEM_PROMPT,
            messages=[
                {"role": "user", "content": f"{prompt}\n\nSource URL: {url}\n\n<page>\n{markdown}\n</page>"}
            ],
        )
        if response.stop_reason == "refusal":
            raise ExtractionError(f"Model declined to extract from {url}")
        if response.stop_reason == "max_tokens":
            raise ExtractionError(f"Reply truncated for {url}; raise max_tokens or narrow the schema")
        # Take the last text block: after a server-side fallback, earlier blocks may
        # hold partial output from the model that declined.
        text = next((b.text for b in reversed(response.content) if b.type == "text"), None)
        if text is None:
            raise ExtractionError(f"No JSON in reply for {url} (stop_reason={response.stop_reason})")
        try:
            result: dict[str, Any] = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ExtractionError(f"Invalid JSON in reply for {url}: {exc}") from exc
        return result

    async def extract(
        self, html: str, schema: dict[str, Any], prompt: str = "Extract the data.", url: str = ""
    ) -> list[dict[str, Any]]:
        """Return one result per chunk of the page (almost always exactly one)."""
        md = to_markdown(html, base_url=url)
        return [await self._extract_chunk(part, schema, prompt, url) for part in chunk(md)]

    async def extract_response(
        self, response: Response, schema: dict[str, Any], prompt: str = "Extract the data."
    ) -> list[dict[str, Any]]:
        """:meth:`extract` for a crawled :class:`~crawlwise.core.models.Response`."""
        return await self.extract(response.text, schema, prompt, url=response.url)
