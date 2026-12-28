"""Conservative import helpers for AMFI, RBI DBIE and data.gov.in exports."""
from __future__ import annotations

import csv
import io
import json
from urllib.parse import urljoin, urlsplit
import requests


ALLOWED_DATA_HOSTS = {"www.amfiindia.com", "amfiindia.com", "data.rbi.org.in", "dbie.rbi.org.in", "api.data.gov.in"}


def validate_public_data_url(url: str) -> None:
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or parts.hostname not in ALLOWED_DATA_HOSTS:
        raise ValueError("Only allow-listed official HTTPS data hosts are permitted")


def fetch_public_csv(url: str, timeout: int = 30,
                     max_bytes: int = 25 * 1024 * 1024) -> bytes:
    """Fetch an official CSV export, validating every redirect and streamed size."""
    current_url = url
    headers = {"User-Agent": "StockIntelResearch/0.1"}
    for _ in range(6):
        validate_public_data_url(current_url)
        response = requests.get(
            current_url, timeout=timeout, stream=True,
            headers=headers, allow_redirects=False,
        )
        if response.status_code in {301, 302, 303, 307, 308}:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("Official data redirect omitted its Location header")
            current_url = urljoin(current_url, location)
            continue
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
    raise ValueError("Official data download exceeded the maximum redirect count")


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
