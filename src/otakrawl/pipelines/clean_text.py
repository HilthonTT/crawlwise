from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from ..core.models import Item
from .base import Pipeline

# Whitespace other than a line break: spaces, tabs, no-break spaces, form feeds...
_SPACES = re.compile(r"[^\S\n]+")
_BLANK_LINES = re.compile(r"\n{3,}")


def clean_text(text: str) -> str:
    """Tidy whitespace but keep the line structure (Markdown stays Markdown).

    Line breaks are kept (``\r\n`` becomes ``\n``); runs of spaces and tabs
    inside a line become one space, while the indentation at the start of a line
    is kept; spaces at the end of a line go; three or more line breaks in a row
    become one blank line; whitespace around the whole text goes.
    """
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.lstrip()
        indent = line[: len(line) - len(stripped)]
        rest = _SPACES.sub(" ", stripped).rstrip()
        lines.append(indent + rest if rest else "")
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_clean(v) for v in value)
    return value


class CleanTextPipeline(Pipeline):
    """Tidy the whitespace of string fields, keeping their lines (see :func:`clean_text`).

    Strings inside lists and dicts are cleaned too.

    Args:
        fields: Clean only these top-level fields (``None``: all of them).
        exclude: Leave these top-level fields as they are.
    """

    def __init__(self, fields: Iterable[str] | None = None, exclude: Iterable[str] | None = None) -> None:
        self.fields = frozenset(fields) if fields is not None else None
        self.exclude = frozenset(exclude or ())

    async def process_item(self, item: Item) -> Item:
        for key, value in list(item.items()):
            if key in self.exclude or (self.fields is not None and key not in self.fields):
                continue
            item[key] = _clean(value)
        return item
