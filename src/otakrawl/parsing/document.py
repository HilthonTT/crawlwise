from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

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


def join_url(base: str, href: str) -> str | None:
    """``urljoin(base, href)``, or None when either is not a well-formed URL.

    ``urljoin`` raises ``ValueError`` on some malformed links found in the wild,
    such as an unclosed IPv6 bracket (``http://[oops/``); one bad link on a page
    must not fail the whole page.
    """
    try:
        url = urljoin(base, href)
        urlsplit(url)  # urljoin can pass a malformed absolute href through unchecked
    except ValueError:
        return None
    return url


def document_base(root: HtmlElement, url: str) -> str:
    """The URL relative links of ``root``'s document resolve against.

    That is the first ``<base href>`` resolved against ``url`` (HTML Living
    Standard), or ``url`` itself when there is none or it is not http(s).
    """
    hrefs = root.getroottree().getroot().xpath("(//base[@href])[1]/@href")
    if not hrefs:
        return url
    base = join_url(url, str(hrefs[0]).strip())
    return base if base is not None and urlsplit(base).scheme in ("http", "https") else url
