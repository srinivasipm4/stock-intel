"""Conservative import helpers for AMFI, RBI DBIE and data.gov.in exports."""
from __future__ import annotations

import csv
import io
from urllib.parse import urljoin, urlsplit

import requests


ALLOWED_EXACT_HOSTS = {
    "www.amfiindia.com", "amfiindia.com", "portal.amfiindia.com",
    "data.rbi.org.in", "dbie.rbi.org.in",
    "api.data.gov.in",
}


def _allowed_host(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    return (
        host in ALLOWED_EXACT_HOSTS
        or host.endswith(".amfiindia.com")
        or host.endswith(".rbi.org.in")
    )


def validate_public_data_url(url: str) -> None:
    parts = urlsplit(str(url or ""))
    if (parts.scheme != "https" or parts.username or parts.password
            or parts.port not in (None, 443) or not _allowed_host(parts.hostname or "")):
        raise ValueError("Only official HTTPS AMFI/RBI/data.gov.in URLs on standard ports are allowed")


def fetch_public_csv(url: str, timeout: int = 30,
                     max_bytes: int = 25 * 1024 * 1024) -> bytes:
    """Fetch an official CSV export, validating redirects before following them."""
    current_url = url
    for _ in range(6):
        validate_public_data_url(current_url)
        response = requests.get(
            current_url, timeout=timeout, stream=True,
            headers={"User-Agent": "StockIntelResearch/0.1"},
            allow_redirects=False,
        )
        try:
            status = int(getattr(response, "status_code", 200))
            if status in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                if not location:
                    raise ValueError("Official data redirect omitted its Location header")
                current_url = urljoin(current_url, location)
                continue
            response.raise_for_status()
            final_url = getattr(response, "url", current_url)
            validate_public_data_url(final_url)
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
            payload = b"".join(chunks)
            if not payload:
                raise ValueError("Official data download returned an empty response")
            return payload
        finally:
            response.close()
    raise ValueError("Official data download exceeded the maximum redirect count")


def parse_public_csv(payload: bytes, source: str) -> dict:
    text = payload.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    rows = [dict(row) for row in reader]
    return {
        "source": source,
        "headers": reader.fieldnames or [],
        "row_count": len(rows),
        "rows": rows,
        "status": "parsed" if reader.fieldnames else "missing_headers",
    }


def parse_public_excel(payload: bytes, source: str, sheet_name=0) -> dict:
    """Import an official RBI/data.gov export without silently coercing missing cells."""
    import pandas as pd
    frame = pd.read_excel(io.BytesIO(payload), sheet_name=sheet_name)
    frame = frame.astype(object).where(frame.notna(), None)
    return {
        "source": source,
        "headers": [str(x) for x in frame.columns],
        "row_count": int(len(frame)),
        "rows": frame.to_dict(orient="records"),
        "status": "parsed",
    }


def parse_amfi_nav_text(payload: bytes) -> dict:
    """Parse AMFI's 8-column semicolon NAV export with its official field order."""
    text = payload.decode("utf-8-sig", errors="replace")
    rows = []
    header = None
    for line in text.splitlines():
        parts = [item.strip() for item in line.split(";")]
        if not parts or not parts[0]:
            continue
        if parts[0].lower() == "scheme code":
            header = [item.lower() for item in parts]
            continue
        if not parts[0].isdigit() or len(parts) < 8:
            continue
        try:
            nav_value = float(parts[6].replace(",", ""))
        except (TypeError, ValueError):
            continue
        rows.append({
            "scheme_code": parts[0],
            "isin_dividend_or_growth": parts[1],
            "isin_reinvestment": parts[2],
            "scheme_name": parts[3],
            "plan": parts[4],
            "option": parts[5],
            "nav": nav_value,
            "date": parts[7],
        })
    return {
        "source": "AMFI NAV text",
        "headers": header,
        "row_count": len(rows),
        "rows": rows,
        "data_type": "scheme_nav_not_fii_dii_or_stock_ownership",
    }


def fetch_data_gov_in_resource(resource_url: str, api_key: str, *,
                               limit: int = 1000, timeout: int = 30) -> dict:
    """Fetch a user-selected data.gov.in resource; never guess dataset identifiers."""
    validate_public_data_url(resource_url)
    if urlsplit(resource_url).hostname != "api.data.gov.in":
        raise ValueError("A data.gov.in API resource URL is required")
    if not api_key or len(api_key.strip()) < 8:
        raise ValueError("A data.gov.in API key must be supplied by the operator")
    if not 1 <= int(limit) <= 10000:
        raise ValueError("limit must be between 1 and 10000")
    response = requests.get(
        resource_url,
        params={"api-key": api_key, "format": "json", "limit": int(limit)},
        timeout=timeout,
        headers={"User-Agent": "StockIntelResearch/0.1"},
        allow_redirects=False,
    )
    if 300 <= getattr(response, "status_code", 200) < 400:
        location = response.headers.get("Location")
        response.close()
        if location:
            validate_public_data_url(urljoin(resource_url, location))
        raise ValueError("data.gov.in API redirect is not followed; use its canonical resource URL")
    try:
        response.raise_for_status()
        validate_public_data_url(response.url)
        payload = response.json()
    finally:
        response.close()
    if not isinstance(payload, dict) or not isinstance(payload.get("records", []), list):
        raise ValueError("Unexpected data.gov.in response schema")
    return {
        "source": "data.gov.in",
        "total": payload.get("total"),
        "count": payload.get("count"),
        "records": payload.get("records", []),
    }
