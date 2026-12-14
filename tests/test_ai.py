"""Claude-powered extraction, against a fake client: no API calls."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from otakrawl.ai.extract import AIExtractor, chunk, strictify
from otakrawl.exceptions import ExtractionError

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "staff": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}}}},
    },
}


def test_strictify_closes_every_object_without_touching_the_input() -> None:
    strict = strictify(SCHEMA)
    assert strict["additionalProperties"] is False
    assert strict["required"] == ["title", "staff"]
    assert strict["properties"]["staff"]["items"]["additionalProperties"] is False
    assert "additionalProperties" not in SCHEMA


def test_chunk_keeps_every_character() -> None:
    text = "\n\n".join(["a" * 30, "b" * 30, "c" * 100])
    parts = chunk(text, size=40)
    assert all(len(p) <= 40 for p in parts)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


class FakeMessages:
    def __init__(self, reply: Any) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return self.reply


def _client(stop_reason: str, *texts: str) -> tuple[Any, FakeMessages]:
    content = [SimpleNamespace(type="text", text=t) for t in texts]
    messages = FakeMessages(SimpleNamespace(stop_reason=stop_reason, content=content))
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


def test_extract_sends_a_strict_schema_and_reads_the_last_text_block() -> None:
    client, messages = _client("end_turn", '{"partial": true}', json.dumps({"title": "Frieren", "staff": []}))
    result = asyncio.run(
        AIExtractor(client=client).extract("<h1>Frieren</h1>", SCHEMA, url="https://x.example")
    )
    assert result == [{"title": "Frieren", "staff": []}]
    sent = messages.calls[0]
    assert sent["output_config"]["format"]["schema"] == strictify(SCHEMA)
    assert sent["fallbacks"] == "default"


@pytest.mark.parametrize(
    ("stop_reason", "texts"),
    [("refusal", ()), ("max_tokens", ('{"title": "Fri',)), ("end_turn", ()), ("end_turn", ("not json",))],
)
def test_extract_failures_raise_extraction_error(stop_reason: str, texts: tuple[str, ...]) -> None:
    client, _ = _client(stop_reason, *texts)
    with pytest.raises(ExtractionError):
        asyncio.run(AIExtractor(client=client).extract("<p>x</p>", SCHEMA))
