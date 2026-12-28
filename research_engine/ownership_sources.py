"""NSE shareholding-pattern filing index and XBRL download adapter.

The NSE page exposes a public JSON-backed filing table. The API is not
formally documented; this module therefore validates response shape, issuer
symbol, URL host and XBRL identity before returning filing data.
"""
from __future__ import annotations

from datetime import date, datetime
from urllib.parse import urljoin
import re
import requests

from dateutil import parser as date_parser

from .source_catalog import validate_official_download_url


NSE_SHAREHOLDING_PAGE = "https://www.nseindia.in/companies-listing/corporate-filings-shareholding-pattern"
NSE_SHAREHOLDING_API = "https://www.nseindia.com/api/corporate-share-holdings-master"


def _parse_nse_date(value):
    if not value:
        return None
    try:
        return date_parser.parse(str(value), dayfirst=True, fuzzy=False).date()
    except (ValueError, TypeError, OverflowError):
        return None


def make_nse_session(timeout: int = 30) -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-IN,en;q=0.9",
        "Referer": NSE_SHAREHOLDING_PAGE,
    })
    bootstrap = session.get("https://www.nseindia.com/", timeout=timeout)
    bootstrap.raise_for_status()
    validate_official_download_url(bootstrap.url)
    return session


def fetch_shareholding_filing_index(symbol: str, segment: str = "equities",
                                    session: requests.Session | None = None,
                                    timeout: int = 30) -> dict:
    """Return validated filings for one exact NSE ticker and segment."""
    ticker = str(symbol or "").strip().upper()
    if not ticker or not ticker.replace("-", "").replace("&", "").isalnum():
        raise ValueError("A valid NSE symbol is required")
    index = str(segment or "").strip().lower()
    if index not in {"equities", "sme"}:
        raise ValueError("segment must be equities or sme")
    own_session = session is None
    client = session or make_nse_session(timeout)
    try:
        response = client.get(
            NSE_SHAREHOLDING_API,
            params={"index": index, "symbol": ticker},
            headers={
                "Referer": NSE_SHAREHOLDING_PAGE,
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=timeout,
        )
        response.raise_for_status()
        validate_official_download_url(response.url)
        body = response.json()
        if isinstance(body, dict):
            records = body.get("data") or body.get("records")
        else:
            records = body
        if not isinstance(records, list):
            raise ValueError("Unexpected NSE shareholding-index response shape")
        filings = []
        for item in records:
            if not isinstance(item, dict):
                continue
            xbrl = str(item.get("xbrl") or item.get("xbrlUrl") or item.get("xbrl_url") or "").strip()
            if not xbrl:
                continue
            validate_official_download_url(xbrl)
            response_symbol = str(
                item.get("symbol") or item.get("symbolName") or item.get("underlyingSymbol") or ""
            ).strip().upper()
            if not response_symbol or response_symbol != ticker:
                continue
            as_on = _parse_nse_date(item.get("date") or item.get("asOnDate") or item.get("periodEndDate"))
            submission = _parse_nse_date(item.get("submissionDate") or item.get("broadcastDate"))
            filings.append({
                "symbol": ticker,
                "segment": index,
                "as_on_date": as_on,
                "submission_date": submission,
                "xbrl_url": xbrl,
                "record_id": item.get("recordId") or item.get("record_id"),
                "revised": item.get("revisedData") or item.get("revised"),
                "format": item.get("format"),
                "raw_metadata": item,
            })
        filings.sort(key=lambda item: (
            item["as_on_date"] or date.min,
            item["submission_date"] or date.min,
            str(item.get("record_id") or ""),
        ), reverse=True)
        return {
            "symbol": ticker, "segment": index,
            "response_count": len(records), "filings": filings,
            "latest": filings[0] if filings else None,
            "status": "found" if filings else "no_xbrl_filings",
        }
    finally:
        if own_session:
            client.close()


def download_shareholding_xbrl(filing: dict, *,
                               session: requests.Session | None = None,
                               timeout: int = 30,
                               max_bytes: int = 20 * 1024 * 1024) -> bytes:
    """Download one XBRL file, validating each redirect before following it."""
    url = str(filing.get("xbrl_url") or "").strip()
    validate_official_download_url(url)
    own_session = session is None
    client = session or make_nse_session(timeout)
    current_url = url
    try:
        for _ in range(6):
            validate_official_download_url(current_url)
            response = client.get(current_url, timeout=timeout, stream=True,
                                  allow_redirects=False)
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                response.close()
                if not location:
                    raise ValueError("XBRL redirect omitted its Location header")
                current_url = urljoin(current_url, location)
                continue
            try:
                response.raise_for_status()
                validate_official_download_url(response.url)
                length = response.headers.get("Content-Length")
                if length and int(length) > max_bytes:
                    raise ValueError("Shareholding XBRL exceeds configured size limit")
                parts, total = [], 0
                for chunk in response.iter_content(chunk_size=128 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("Shareholding XBRL exceeds configured size limit")
                    parts.append(chunk)
                payload = b"".join(parts)
                if not re.search(rb"<(?:[A-Za-z_][\\w.-]*:)?xbrl\\b", payload[:4096], re.I):
                    raise ValueError("NSE shareholding response is not an XBRL document")
                return payload
            finally:
                response.close()
        raise ValueError("XBRL download exceeded the maximum redirect count")
    finally:
        if own_session:
            client.close()
