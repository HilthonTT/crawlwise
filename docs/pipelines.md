# Item pipelines

Each item passes through the pipelines in order. Subclass `Pipeline` and override `open()`,
`process_item(item)` (return the item, or `None` to drop it) and `close()`, which runs even when
the crawl fails. An exception in `process_item` drops that item only, counted as
`pipeline_errors` in the engine's stats. In a resumable crawl (`job_dir`), `resumed` is `True` when the run continues an
earlier one, and what `get_state()` returns is saved with the job and handed back to
`set_state()` before `open()`: `JsonLinesPipeline` then appends to its file instead of
starting it again, and `DedupePipeline` remembers what it saw before the stop.

```python
from otakrawl.pipelines import CleanTextPipeline, DedupePipeline, JsonLinesPipeline, Pipeline


class RequireTitle(Pipeline):
    async def process_item(self, item):
        return item if item.get("title") else None


pipelines = [
    CleanTextPipeline(),               # tidy whitespace in string fields, keeping line breaks
    RequireTitle(),
    DedupePipeline(keys=["url"]),      # drop repeats; without keys, compares whole items
    JsonLinesPipeline("posts.jsonl"),  # one JSON object per line, written in batches off the event loop
]
```
