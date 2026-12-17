from __future__ import annotations

import asyncio
import atexit
import contextlib
import json
import os
import tempfile
import threading
import weakref
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lxml import etree
from lxml import html as lxml_html
from lxml.html import HtmlElement

from .document import document_base, join_url, parse_html

#: Minimum similarity (0..1) for an adaptive match to be accepted.
ADAPTIVE_THRESHOLD = 0.55

#: Stores with unsaved changes, written when the interpreter exits.
_DIRTY_STORES: weakref.WeakSet[AdaptiveStore] = weakref.WeakSet()


@atexit.register
def _flush_dirty_stores() -> None:
    for store in list(_DIRTY_STORES):
        store.flush()


async def flush_dirty_stores() -> None:
    """Write every store with unsaved changes, off the event loop (the engine's last step)."""
    for store in list(_DIRTY_STORES):
        await store.aflush()


class AdaptiveStore:
    """Element fingerprints in a JSON file, keyed by domain and selector identifier.

    Writes are skipped when nothing changed and are atomic (temp file + rename),
    so a crash cannot leave a corrupt store; a corrupt or missing file loads as empty.

    Outside an event loop each change is written at once. Inside one (a crawl),
    writing the file would block every other request, so changes are kept in
    memory and written by :meth:`flush`: the engine calls it when a crawl ends,
    and it runs at interpreter exit for anything left over.
    """

    def __init__(self, path: str | Path = ".otakrawl_adaptive.json") -> None:
        self.path = Path(path)
        self._lock = threading.Lock()  # guards data, _dirty and _version
        self._write_lock = threading.Lock()  # one file write at a time
        self._dirty = False
        self._version = 0  # bumped by each change
        self._written = 0  # version of the data on disk
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            data = None
        self.data: dict[str, dict[str, dict[str, Any]]] = data if isinstance(data, dict) else {}

    def save(self, domain: str, identifier: str, fingerprint: dict[str, Any]) -> None:
        with self._lock:
            bucket = self.data.setdefault(domain, {})
            if bucket.get(identifier) == fingerprint:
                return
            bucket[identifier] = fingerprint
            self._dirty = True
            self._version += 1
        try:
            asyncio.get_running_loop()
        except RuntimeError:  # plain synchronous code: nothing to block
            self.flush()
        else:
            _DIRTY_STORES.add(self)

    def _snapshot(self) -> tuple[int, str] | None:
        """The pending data as JSON text with its version, or None when nothing changed.

        Taken under the lock in the caller's thread, so a write running in a worker
        thread never reads the dict while the event loop changes it.
        """
        with self._lock:
            if not self._dirty:
                return None
            text = json.dumps(self.data, indent=2)
            self._dirty = False
            version = self._version
        _DIRTY_STORES.discard(self)
        return version, text

    def _write(self, version: int, text: str) -> None:
        """Write a snapshot atomically; an older snapshot never replaces a newer one."""
        with self._write_lock:
            if version <= self._written:
                return
            try:
                # A unique temp file per write: two writers never share one.
                fd, tmp = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(text)
                    os.replace(tmp, self.path)
                except BaseException:
                    with contextlib.suppress(OSError):
                        os.unlink(tmp)
                    raise
            except BaseException:
                with self._lock:  # keep the changes pending for the next flush
                    self._dirty = True
                _DIRTY_STORES.add(self)
                raise
            self._written = version

    def flush(self) -> None:
        """Write pending changes to disk (does nothing when there are none)."""
        snapshot = self._snapshot()
        if snapshot is not None:
            self._write(*snapshot)

    async def aflush(self) -> None:
        """:meth:`flush` for use inside an event loop: the data is serialized here,
        on the loop, and only the file write runs in a worker thread."""
        snapshot = self._snapshot()
        if snapshot is not None:
            await asyncio.to_thread(self._write, *snapshot)

    def load(self, domain: str, identifier: str) -> dict[str, Any] | None:
        return self.data.get(domain, {}).get(identifier)


def _tag(el: HtmlElement) -> str:
    """The element's tag as text ('' for comments and processing instructions)."""
    return el.tag if isinstance(el.tag, str) else ""


def _shape(el: HtmlElement) -> dict[str, Any]:
    """Every fingerprint feature except the text, which is the costly one to compute."""
    parent = el.getparent()
    return {
        "tag": _tag(el),
        "attrs": dict(el.attrib),
        "path": [_tag(a) for a in reversed(list(el.iterancestors()))],
        "parent_tag": _tag(parent) if parent is not None else "",
        # A comment's tag is a function: it is not an element, and not JSON either.
        "siblings": [s.tag for s in parent if isinstance(s.tag, str)] if parent is not None else [],
    }


def _text(el: HtmlElement) -> str:
    return (el.text_content() or "").strip()[:200]


def fingerprint(el: HtmlElement) -> dict[str, Any]:
    """Describe an element with features that tend to survive redesigns."""
    return {**_shape(el), "text": _text(el)}


# Weight of each fuzzy-compared feature; tag (2) and parent tag (0.5) are exact matches.
_FUZZY_WEIGHTS = (("attrs", 2.0), ("path", 1.5), ("siblings", 1.0))
_TEXT_WEIGHT = 3.0


def _matcher(a: object, b: object) -> SequenceMatcher[str]:
    return SequenceMatcher(None, str(a), str(b))


def _comparable(fp: dict[str, Any], cand: dict[str, Any], key: str) -> tuple[object, object]:
    if key == "attrs":
        return sorted(fp["attrs"].items()), sorted(cand["attrs"].items())
    return fp[key], cand[key]


def similarity(
    fp: dict[str, Any], el: HtmlElement, ignore_text: bool = False, floor: float | None = None
) -> float:
    """Score 0..1 of how much ``el`` resembles fingerprint ``fp``.

    Weights: tag 2, text 3, attributes 2, DOM path 1.5, parent 0.5, siblings 1.
    ``ignore_text`` drops the text term (sibling list items differ in content by design).

    With ``floor``, an element that provably cannot score above it returns 0.0
    early: cheap upper bounds (:meth:`SequenceMatcher.quick_ratio`) are checked
    before the exact comparisons, and the element's text is read last.
    """
    if not isinstance(el.tag, str):  # comments, processing instructions
        return 0.0
    total = 7.0 if ignore_text else 10.0
    cand = _shape(el)
    exact = (2.0 if fp["tag"] == cand["tag"] else 0.0) + (
        0.5 if fp["parent_tag"] == cand["parent_tag"] else 0.0
    )
    matchers = [(w, _matcher(*_comparable(fp, cand, k))) for k, w in _FUZZY_WEIGHTS]
    text_bound = 0.0 if ignore_text else _TEXT_WEIGHT

    if floor is not None:
        limit = floor * total
        if exact + sum(w * m.real_quick_ratio() for w, m in matchers) + text_bound <= limit:
            return 0.0
        if exact + sum(w * m.quick_ratio() for w, m in matchers) + text_bound <= limit:
            return 0.0
    score = exact + sum(w * m.ratio() for w, m in matchers)
    if floor is not None and score + text_bound <= floor * total:
        return 0.0
    if not ignore_text:
        score += _TEXT_WEIGHT * _matcher(fp["text"], _text(el)).ratio()
    return score / total


class Selector:
    """A wrapper around one lxml element with CSS/XPath queries and helpers.

    Fingerprints for ``auto_save``/``adaptive`` go to ``store``. Without one, the
    process-wide ``Selector.store`` is used, created lazily on first use; assign
    your own :class:`AdaptiveStore` to either to choose the file. Selectors
    returned by a query share their parent's store.
    """

    store: AdaptiveStore | None = None

    def __init__(
        self,
        text: str | None = None,
        *,
        root: HtmlElement | None = None,
        url: str = "",
        store: AdaptiveStore | None = None,
    ) -> None:
        self.root: HtmlElement = root if root is not None else parse_html(text)
        self.url = url
        self._store = store

    def _child(self, el: HtmlElement) -> Selector:
        return Selector(root=el, url=self.url, store=self._store)

    def css(
        self, query: str, *, identifier: str | None = None, auto_save: bool = False, adaptive: bool = False
    ) -> SelectorList:
        """Run a CSS query. ``identifier`` keys the stored fingerprint (default: the query)."""
        return self._finish(self.root.cssselect(query), identifier or query, auto_save, adaptive)

    def xpath(
        self, query: str, *, identifier: str | None = None, auto_save: bool = False, adaptive: bool = False
    ) -> SelectorList:
        """Run an XPath query; only element results are kept."""
        found = [r for r in self.root.xpath(query) if isinstance(r, HtmlElement)]
        return self._finish(found, identifier or query, auto_save, adaptive)

    def _active_store(self) -> AdaptiveStore:
        if self._store is not None:
            return self._store
        if Selector.store is None:
            Selector.store = AdaptiveStore()
        return Selector.store

    def _finish(self, found: list[HtmlElement], key: str, auto_save: bool, adaptive: bool) -> SelectorList:
        if auto_save or adaptive:
            store = self._active_store()
            domain = urlsplit(self.url).netloc or "local"
            if found and auto_save:
                store.save(domain, key, fingerprint(found[0]))
            if not found and adaptive:
                fp = store.load(domain, key)
                if fp:
                    best = self._best_match(fp)
                    if best is not None:
                        found = [best]
        return SelectorList(self._child(e) for e in found)

    def _best_match(self, fp: dict[str, Any]) -> HtmlElement | None:
        """The element most like ``fp`` scoring above the threshold, or ``None``.

        Elements with the fingerprint's tag are scored first: they usually hold
        the best match, which then raises the bar that prunes all the others.
        """
        best: HtmlElement | None = None
        best_score = ADAPTIVE_THRESHOLD
        elements = list(self.root.iter(etree.Element))
        same_tag = [e for e in elements if e.tag == fp["tag"]]
        others = [e for e in elements if e.tag != fp["tag"]]
        for el in same_tag + others:
            score = similarity(fp, el, floor=best_score)
            if score > best_score:
                best, best_score = el, score
        return best

    @property
    def text(self) -> str:
        """All text inside the element, whitespace collapsed."""
        return " ".join(self.root.text_content().split())

    @property
    def attrib(self) -> dict[str, str]:
        return dict(self.root.attrib)

    @property
    def html(self) -> str:
        """Outer HTML of the element."""
        return lxml_html.tostring(self.root, encoding="unicode")

    @property
    def base_url(self) -> str:
        """What relative links resolve against: the page's ``<base href>``, else :attr:`url`."""
        return document_base(self.root, self.url)

    def links(self) -> list[str]:
        """Absolute http(s) links under this element (mailto:, javascript: etc. dropped).

        Relative links are resolved against :attr:`base_url`, as a browser would.
        Malformed links (such as ``http://[oops/``) are skipped.
        """
        base = self.base_url
        hrefs = ((a.get("href") or "").strip() for a in self.root.iter("a"))
        urls = (join_url(base, h) for h in hrefs if h)
        return [u for u in urls if u is not None and urlsplit(u).scheme in ("http", "https")]

    def find_similar(self, threshold: float = 0.6) -> SelectorList:
        """Other elements on the page shaped like this one (e.g. the other product cards)."""
        fp = fingerprint(self.root)
        page = self.root.getroottree().getroot()
        tag = _tag(self.root)
        if not tag:
            return SelectorList()
        matches = [
            e
            for e in page.iter(tag)
            if e is not self.root and similarity(fp, e, ignore_text=True) >= threshold
        ]
        return SelectorList(self._child(e) for e in matches)

    def __repr__(self) -> str:
        return f"<Selector {_tag(self.root) or '?'} {self.text[:40]!r}>"


class SelectorList(list[Selector]):
    """A list of selectors with Scrapy-style chainable helpers."""

    def css(self, query: str) -> SelectorList:
        return SelectorList(m for s in self for m in s.css(query))

    def xpath(self, query: str) -> SelectorList:
        return SelectorList(m for s in self for m in s.xpath(query))

    def get(self, default: str | None = None) -> str | None:
        """Text of the first element, or ``default``."""
        return self[0].text if self else default

    def getall(self) -> list[str]:
        """Text of every element."""
        return [s.text for s in self]

    def attr(self, name: str, default: str | None = None) -> str | None:
        """Attribute of the first element, or ``default``."""
        return self[0].attrib.get(name, default) if self else default
