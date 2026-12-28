"""Conservative import helpers for AMFI, RBI DBIE and data.gov.in exports."""
from __future__ import annotations

import csv
import io
from urllib.parse import urlsplit
import requests


ALLOWED_DATA_HOSTS = {"www.amfiindia.com", "amfiindia.com", "data.rbi.org.in", "dbie.rbi.org.in", "api.data.gov.in"}


def validate_public_data_url(url: str) -> None:
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or parts.hostname not in ALLOWED_DATA_HOSTS:
        raise ValueError("Only allow-listed official HTTPS data hosts are permitted")


def fetch_public_csv(url: str, timeout: int = 30) -> bytes:
    validate_public_data_url(url)
    response = requests.get(url, timeout=timeout, headers={"User-Agent": "StockIntelResearch/0.1"})
    response.raise_for_status()
    if len(response.content) > 25 * 1024 * 1024:
        raise ValueError("Dataset exceeds 25 MiB safety limit")
    return response.content


def parse_public_csv(payload: bytes, source: str) -> dict:
    text = payload.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    rows = [dict(row) for row in reader]
    return {"source": source, "headers": reader.fieldnames or [],
            "row_count": len(rows), "rows": rows,
            "status": "parsed" if reader.fieldnames else "missing_headers"}
