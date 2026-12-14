from __future__ import annotations

import json
import os
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from lxml import html as lxml_html
from lxml.html import HtmlElement

from .document import parse_html

#: Minimum similarity (0..1) for an adaptive match to be accepted.
ADAPTIVE_THRESHOLD = 0.55


class AdaptiveStore:
    """Element fingerprints in a JSON file, keyed by domain and selector identifier.

    Writes are skipped when nothing changed and are atomic (temp file + rename),
    so a crash cannot leave a corrupt store; a corrupt or missing file loads as empty.
    """

    def __init__(self, path: str | Path = ".otakrawl_adaptive.json") -> None:
        self.path = Path(path)
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            data = None
        self.data: dict[str, dict[str, dict[str, Any]]] = data if isinstance(data, dict) else {}

    def save(self, domain: str, identifier: str, fingerprint: dict[str, Any]) -> None:
        bucket = self.data.setdefault(domain, {})
        if bucket.get(identifier) == fingerprint:
            return
        bucket[identifier] = fingerprint
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), "utf-8")
        os.replace(tmp, self.path)

    def load(self, domain: str, identifier: str) -> dict[str, Any] | None:
        return self.data.get(domain, {}).get(identifier)


def fingerprint(el: HtmlElement) -> dict[str, Any]:
    """Describe an element with features that tend to survive redesigns."""
    parent = el.getparent()
    return {
        "tag": el.tag,
        "attrs": dict(el.attrib),
        "text": (el.text_content() or "").strip()[:200],
        "path": [a.tag for a in reversed(list(el.iterancestors()))],
        "parent_tag": parent.tag if parent is not None else "",
        # A comment's tag is a function: it is not an element, and not JSON either.
        "siblings": [s.tag for s in parent if isinstance(s.tag, str)] if parent is not None else [],
    }


def _ratio(a: object, b: object) -> float:
    return SequenceMatcher(None, str(a), str(b)).ratio()


def similarity(fp: dict[str, Any], el: HtmlElement, ignore_text: bool = False) -> float:
    """Score 0..1 of how much ``el`` resembles fingerprint ``fp``.

    Weights: tag 2, text 3, attributes 2, DOM path 1.5, parent 0.5, siblings 1.
    ``ignore_text`` drops the text term (sibling list items differ in content by design).
    """
    if not isinstance(el.tag, str):  # comments, processing instructions
        return 0.0
    cand = fingerprint(el)
    score = 2.0 if fp["tag"] == cand["tag"] else 0.0
    score += 0.0 if ignore_text else 3.0 * _ratio(fp["text"], cand["text"])
    score += 2.0 * _ratio(sorted(fp["attrs"].items()), sorted(cand["attrs"].items()))
    score += 1.5 * _ratio(fp["path"], cand["path"])
    score += 0.5 if fp["parent_tag"] == cand["parent_tag"] else 0.0
    score += 1.0 * _ratio(fp["siblings"], cand["siblings"])
    return score / (7.0 if ignore_text else 10.0)


class Selector:
    """A wrapper around one lxml element with CSS/XPath queries and helpers.

    ``Selector.store`` is shared process-wide and created lazily on first
    ``auto_save``/``adaptive`` use; assign your own :class:`AdaptiveStore` to
    choose its location.
    """

    store: AdaptiveStore | None = None

    def __init__(self, text: str | None = None, *, root: HtmlElement | None = None, url: str = "") -> None:
        self.root: HtmlElement = root if root is not None else parse_html(text)
        self.url = url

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

    def _finish(self, found: list[HtmlElement], key: str, auto_save: bool, adaptive: bool) -> SelectorList:
        if (auto_save or adaptive) and Selector.store is None:
            Selector.store = AdaptiveStore()
        store = Selector.store
        domain = urlsplit(self.url).netloc or "local"
        if found and auto_save and store is not None:
            store.save(domain, key, fingerprint(found[0]))
        if not found and adaptive and store is not None:
            fp = store.load(domain, key)
            if fp:
                score, best = max(
                    ((similarity(fp, e), e) for e in self.root.iter()),
                    key=lambda pair: pair[0],
                    default=(0.0, None),
                )
                if best is not None and score > ADAPTIVE_THRESHOLD:
                    found = [best]
        return SelectorList(Selector(root=e, url=self.url) for e in found)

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

    def links(self) -> list[str]:
        """Absolute http(s) links under this element (mailto:, javascript: etc. dropped)."""
        hrefs = ((a.get("href") or "").strip() for a in self.root.iter("a"))
        urls = (urljoin(self.url, h) for h in hrefs if h)
        return [u for u in urls if urlsplit(u).scheme in ("http", "https")]

    def find_similar(self, threshold: float = 0.6) -> SelectorList:
        """Other elements on the page shaped like this one (e.g. the other product cards)."""
        fp = fingerprint(self.root)
        page = self.root.getroottree().getroot()
        tag = self.root.tag
        if not isinstance(tag, str):  # a comment or processing instruction has no shape to match
            return SelectorList()
        matches = [
            e
            for e in page.iter(tag)
            if e is not self.root and similarity(fp, e, ignore_text=True) >= threshold
        ]
        return SelectorList(Selector(root=e, url=self.url) for e in matches)

    def __repr__(self) -> str:
        tag = self.root.tag if isinstance(self.root.tag, str) else "?"
        return f"<Selector {tag} {self.text[:40]!r}>"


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
