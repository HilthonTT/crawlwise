"""Item pipelines: each item passes through them in order after it is scraped."""

from .base import Pipeline
from .clean_text import CleanTextPipeline
from .dedupe import DedupePipeline
from .json_lines import JsonLinesPipeline

__all__ = [
    "CleanTextPipeline",
    "DedupePipeline",
    "JsonLinesPipeline",
    "Pipeline",
]
