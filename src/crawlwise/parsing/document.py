from __future__ import annotations

import re

from lxml import html as lxml_html
from lxml.html import HtmlElement

_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>", re.IGNORECASE)


def parse_html(text: str | None) -> HtmlElement:
    text = _XML_DECL.sub("", text or "", count=1)
    return lxml_html.fromstring(text if text.strip() else "<html></html>")
