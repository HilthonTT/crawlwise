from __future__ import annotations

import re

from lxml import html as lxml_html
from lxml.html import HtmlElement

_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>", re.IGNORECASE)


def parse_html(text: str | None) -> HtmlElement:
    """Parse HTML, tolerating the two inputs on which lxml raises.

    * an empty or whitespace-only document (``Document is empty``);
    * XHTML that starts with an XML declaration (lxml refuses an encoding
      declaration in ``str`` input; the text is already decoded, so it is dropped).
    """
    text = _XML_DECL.sub("", text or "", count=1)
    return lxml_html.fromstring(text if text.strip() else "<html></html>")
