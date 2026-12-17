from __future__ import annotations

import re

from lxml.html import HtmlElement

from .document import document_base, join_url, parse_html

#: Never useful to a reader or a model.
DROP_TAGS = frozenset({"script", "style", "noscript", "svg", "iframe", "form", "button", "template"})
#: Always boilerplate when only the main content is wanted.
BOILERPLATE_TAGS = frozenset({"nav", "aside"})
#: Boilerplate only at page level: inside an article, <header> holds the article title.
PAGE_LEVEL_ONLY_TAGS = frozenset({"header", "footer"})
SECTIONING_TAGS = frozenset({"article", "section", "main"})
#: class/id fragments that usually mark boilerplate.
BOILERPLATE_HINTS = ("cookie", "banner", "newsletter", "sidebar", "advert", "popup", "modal", "breadcrumb")

_MAIN_QUERIES = ("main", "article", "[role=main]", "#content", ".content")


def main_content(root: HtmlElement) -> HtmlElement:
    """The element that most likely holds the page's real content."""
    for query in _MAIN_QUERIES:
        hits = root.cssselect(query)
        if hits:
            return hits[0]
    body = root.find(".//body")
    return body if body is not None else root


def clean(root: HtmlElement, only_main: bool = True) -> None:
    """Remove comments, scripts and (with ``only_main``) boilerplate, in place."""
    for el in list(root.iter()):
        if not isinstance(el.tag, str):  # comments, processing instructions
            if el.getparent() is not None:
                el.drop_tree()
            continue
        marker = f"{el.get('class', '')} {el.get('id', '')}".lower()
        drop = (
            el.tag in DROP_TAGS
            or (only_main and el.tag in BOILERPLATE_TAGS)
            or (
                only_main
                and el.tag in PAGE_LEVEL_ONLY_TAGS
                and not any(a.tag in SECTIONING_TAGS for a in el.iterancestors())
            )
            or (only_main and any(h in marker for h in BOILERPLATE_HINTS))
        )
        # drop_tree keeps the tail text; never drop the content root itself.
        if drop and el is not root and el.getparent() is not None:
            el.drop_tree()


def to_markdown(html: str, base_url: str = "", only_main: bool = True) -> str:
    """Convert HTML to Markdown.

    ``base_url`` (the page's URL) makes relative links and images absolute; a
    ``<base href>`` in the page takes precedence, as in a browser.
    """
    root = parse_html(html)
    base = document_base(root, base_url)  # before clean(): <base> sits in <head>
    content = main_content(root) if only_main else root
    clean(content, only_main=only_main)
    md = re.sub(r"\n{3,}", "\n\n", _tidy(_render(content, base))).strip()
    return md + "\n"


_LIST_ITEM = re.compile(r"^ *(?:-|\d+\.) ")


def _tidy(md: str) -> str:
    """Drop indentation that came from the HTML source.

    Four leading spaces would turn a paragraph into a Markdown code block. Nested
    list items and fenced code keep their indentation.
    """
    out, in_fence = [], False
    for line in md.split("\n"):
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence:
            line = line.rstrip() if _LIST_ITEM.match(line) else line.strip()
        out.append(line)
    return "\n".join(out)


def _inner(el: HtmlElement, base: str, list_depth: int) -> str:
    parts = [el.text or ""]
    for child in el:
        if isinstance(child.tag, str):
            parts.append(_render(child, base, list_depth))
        parts.append(child.tail or "")
    return "".join(parts)


def _render_list(el: HtmlElement, tag: str, base: str, list_depth: int) -> str:
    try:
        first = int(el.get("start", "1"))
    except ValueError:
        first = 1
    lines: list[str] = []
    items = (c for c in el if getattr(c, "tag", None) == "li")
    for n, li in enumerate(items, start=first):
        bullet = f"{n}." if tag == "ol" else "-"
        inline, nested = [li.text or ""], []
        for child in li:
            if getattr(child, "tag", None) in ("ul", "ol"):
                nested.append(_render(child, base, list_depth + 1).strip("\n"))
            elif isinstance(child.tag, str):
                inline.append(_render(child, base, list_depth))
            inline.append(child.tail or "")
        lines.append(f"{'  ' * list_depth}{bullet} {' '.join(''.join(inline).split())}")
        lines.extend(nested)
    return "\n\n" + "\n".join(lines) + "\n\n"


def _render_table(el: HtmlElement) -> str:
    # A "|" inside a cell would end the cell early.
    rows = [
        [
            " ".join(c.text_content().split()).replace("|", "\\|")
            for c in tr
            if getattr(c, "tag", "") in ("td", "th")
        ]
        for tr in el.iter("tr")
    ]
    rows = [r for r in rows if r]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n\n" + "\n".join(out) + "\n\n"


def _wrap(marker: str, text: str) -> str:
    return f"{marker}{text}{marker}" if text.strip() else text


def _render(el: HtmlElement, base: str, list_depth: int = 0) -> str:
    tag = el.tag.lower() if isinstance(el.tag, str) else ""
    if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        return f"\n\n{'#' * int(tag[1])} {' '.join(_inner(el, base, list_depth).split())}\n\n"
    if tag in {"p", "div", "section", "article", "main", "body"}:
        return f"\n\n{_inner(el, base, list_depth).strip()}\n\n"
    if tag == "br":
        return "  \n"
    # Empty ones (icon fonts use <i class="fa-...">) must not leave "**" or "``" behind.
    if tag in {"strong", "b"}:
        return _wrap("**", _inner(el, base, list_depth).strip())
    if tag in {"em", "i"}:
        return _wrap("*", _inner(el, base, list_depth).strip())
    if tag == "code":
        return _wrap("`", _inner(el, base, list_depth))
    if tag == "pre":
        return f"\n\n```\n{el.text_content().rstrip()}\n```\n\n"
    if tag == "a":
        text = " ".join(_inner(el, base, list_depth).split())
        href = el.get("href", "").strip()
        if not text or not href or href.lower().startswith("javascript:"):
            return text
        url = join_url(base, href)
        return f"[{text}]({url})" if url is not None else text  # a malformed link stays plain text
    if tag == "img":
        src = el.get("src", "")
        if not src or src.startswith("data:"):  # inline images can be megabytes of base64
            return el.get("alt", "")
        url = join_url(base, src)
        return f"![{el.get('alt', '')}]({url})" if url is not None else el.get("alt", "")
    if tag in {"ul", "ol"}:
        return _render_list(el, tag, base, list_depth)
    if tag == "table":
        return _render_table(el)
    if tag == "blockquote":
        body = _inner(el, base, list_depth).strip()
        # Strip each line: indentation from the HTML source would make "> " + 4 spaces a code block.
        return "\n\n" + "\n".join(("> " + line.strip()).rstrip() for line in body.splitlines()) + "\n\n"
    return _inner(el, base, list_depth)
