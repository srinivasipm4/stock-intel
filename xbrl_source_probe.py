"""Read-only probe for official NSE Inline XBRL filing pages.

The NSE *_iXBRL_WEB.html pages may be rendered filing views rather than the
underlying XBRL instance. This probe only downloads same-host XML/XBRL links
explicitly exposed by the page and never guesses undocumented NSE endpoints.
"""
from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse


ALLOWED_HOST = "nsearchives.nseindia.com"


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href", "")
        if href:
            self.links.append(href)


def candidate_instance_links(html: str, base_url: str) -> list[str]:
    parser = _Links()
    parser.feed(html or "")
    result = []
    for href in parser.links:
        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        if (
            parsed.scheme == "https"
            and parsed.hostname == ALLOWED_HOST
            and parsed.path.lower().endswith((".xml", ".xbrl"))
            and absolute not in result
        ):
            result.append(absolute)
    return result


def has_inline_xbrl_markers(payload: bytes | str) -> bool:
    text = payload.decode("utf-8", errors="ignore") if isinstance(payload, bytes) else str(payload)
    lower = text.lower()
    return (
        "ix:nonfraction" in lower
        or "ix:nonnumeric" in lower
        or "xbrli:context" in lower
        or "http://www.xbrl.org/2003/instance" in lower
        or "http://www.xbrl.org/2013/inlineXBRL".lower() in lower
    )
