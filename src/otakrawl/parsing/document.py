from __future__ import annotations

import re

from lxml import etree
from lxml import html as lxml_html
from lxml.html import HtmlElement

_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>", re.IGNORECASE)


def parse_html(text: str | None) -> HtmlElement:
    """Parse HTML; never raises.

    Handles the inputs on which lxml raises:

    * XHTML that starts with an XML declaration (lxml refuses an encoding
      declaration in ``str`` input; the text is already decoded, so it is dropped);
    * a document with no elements (empty, whitespace or only a comment), which
      gives an empty ``<html>``.
    """
    text = _XML_DECL.sub("", text or "", count=1)
    try:
        return lxml_html.fromstring(text) if text.strip() else _empty()
    except etree.ParserError:  # "Document is empty"
        return _empty()


def _empty() -> HtmlElement:
    return lxml_html.fromstring("<html></html>")
