"""Conservative import helpers for AMFI, RBI DBIE and data.gov.in exports."""
from __future__ import annotations

import csv
import io
import json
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



def parse_amfi_nav_text(payload: bytes) -> dict:
    """Parse AMFI's semicolon-delimited NAV text without treating NAV as AUM/flows."""
    text = payload.decode("utf-8-sig", errors="replace")
    rows = []
    for line in text.splitlines():
        parts = [item.strip() for item in line.split(";")]
        if len(parts) < 6 or not parts[0].isdigit():
            continue
        rows.append({
            "scheme_code": parts[0],
            "isin_dividend": parts[1],
            "isin_growth": parts[2],
            "isin_reinvestment": parts[3],
            "scheme_name": parts[4],
            "nav": parts[5],
            "date": parts[6] if len(parts) > 6 else "",
        })
    return {"source": "AMFI NAV text", "row_count": len(rows), "rows": rows,
            "data_type": "scheme_nav_not_fii_dii_or_stock_ownership"}



def parse_public_excel(payload: bytes, source: str, sheet_name=0) -> dict:
    """Import an official RBI/data.gov export without changing cell values."""
    import pandas as pd
    frame = pd.read_excel(io.BytesIO(payload), sheet_name=sheet_name)
    frame = frame.where(frame.notna(), None)
    return {"source": source, "headers": [str(x) for x in frame.columns],
            "row_count": int(len(frame)), "rows": frame.to_dict(orient="records"),
            "status": "parsed"}


def fetch_data_gov_in_resource(resource_url: str, api_key: str, *,
                               limit: int = 1000, timeout: int = 30) -> dict:
    """Fetch a user-selected data.gov.in resource; never discover datasets by guess."""
    validate_public_data_url(resource_url)
    if urlsplit(resource_url).hostname != "api.data.gov.in":
        raise ValueError("A data.gov.in API resource URL is required")
    if not api_key or len(api_key.strip()) < 8:
        raise ValueError("A data.gov.in API key must be supplied by the operator")
    if not 1 <= int(limit) <= 10000:
        raise ValueError("limit must be between 1 and 10000")
    response = requests.get(
        resource_url, params={"api-key": api_key, "format": "json", "limit": int(limit)},
        timeout=timeout, headers={"User-Agent": "StockIntelResearch/0.1"}
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("records", []), list):
        raise ValueError("Unexpected data.gov.in response schema")
    return {"source": "data.gov.in", "total": payload.get("total"),
            "count": payload.get("count"), "records": payload.get("records", [])}
