"""Conservative import helpers for AMFI, RBI DBIE and data.gov.in exports."""
from __future__ import annotations

import csv
import io
import json
from urllib.parse import urlsplit
import requests


ALLOWED_DATA_HOSTS = {
    "amfiindia.com", "www.amfiindia.com", "data.rbi.org.in",
    "dbie.rbi.org.in", "api.data.gov.in",
}


def _is_allowed_host(host: str) -> bool:
    value = (host or "").lower().rstrip(".")
    return (
        value in ALLOWED_DATA_HOSTS
        or value.endswith(".amfiindia.com")
        or value.endswith(".rbi.org.in")
        or value.endswith(".data.gov.in")
    )


def validate_public_data_url(url: str) -> None:
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or not _is_allowed_host(parts.hostname or ""):
        raise ValueError("Only allow-listed official HTTPS data hosts are permitted")


def fetch_public_csv(url: str, timeout: int = 30,
                     max_bytes: int = 25 * 1024 * 1024) -> bytes:
    """Fetch an official CSV export with redirect and streaming-size validation."""
    validate_public_data_url(url)
    response = requests.get(
        url, timeout=timeout, stream=True,
        headers={"User-Agent": "StockIntelResearch/0.1"},
        allow_redirects=True,
    )
    try:
        response.raise_for_status()
        validate_public_data_url(response.url)
        length = response.headers.get("Content-Length")
        if length and int(length) > max_bytes:
            raise ValueError("Dataset exceeds configured size limit")
        chunks, total = [], 0
        for chunk in response.iter_content(chunk_size=256 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Dataset exceeds configured size limit")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        response.close()

