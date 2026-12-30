"""Full-text extraction for publicly accessible article HTML using Trafilatura."""
from __future__ import annotations

from urllib.parse import urlsplit
import ipaddress

import trafilatura


def validate_public_article_url(url: str) -> None:
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("Article extraction requires an HTTPS URL")
    host = parts.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"}:
        raise ValueError("Localhost article URLs are not allowed")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    if not address.is_global:
        raise ValueError("Non-public article IP addresses are not allowed")


def extract_article_html(html: str | bytes, url: str = "") -> dict:
    """Extract readable article text; never bypass paywalls or access controls."""
    if url:
        validate_public_article_url(url)
    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")
    text = trafilatura.extract(
        html, url=url or None, include_comments=False, include_tables=True,
        favor_precision=True, deduplicate=True,
    )
    metadata = trafilatura.extract_metadata(html, default_url=url or None)
    text = (text or "").strip()
    return {
        "url": url,
        "title": getattr(metadata, "title", None) if metadata else None,
        "author": getattr(metadata, "author", None) if metadata else None,
        "date": getattr(metadata, "date", None) if metadata else None,
        "site_name": getattr(metadata, "sitename", None) if metadata else None,
        "text": text,
        "word_count": len(text.split()) if text else 0,
        "status": "extracted" if len(text.split()) >= 40 else "insufficient_article_text",
    }
