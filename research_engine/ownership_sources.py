"""NSE shareholding-pattern filing discovery and safe XBRL download adapter."""
from __future__ import annotations

from datetime import date
from urllib.parse import urljoin
import requests

from dateutil import parser as date_parser
from .source_catalog import validate_official_download_url


NSE_SHAREHOLDING_PAGE = "https://www.nseindia.in/companies-listing/corporate-filings-shareholding-pattern"
NSE_SHAREHOLDING_API = "https://www.nseindia.com/api/corporate-share-holdings-master"
_REDIRECTS = {301, 302, 303, 307, 308}


def _parse_nse_date(value):
    if not value:
        return None
    try:
        return date_parser.parse(str(value), dayfirst=True, fuzzy=False).date()
    except (ValueError, TypeError, OverflowError):
        return None


def _get_official(session, url: str, *, timeout: int = 30,
                  stream: bool = False, max_redirects: int = 5):
    current = url
    for _ in range(max_redirects + 1):
        validate_official_download_url(current)
        response = session.get(
            current, timeout=timeout, stream=stream,
            allow_redirects=False,
            headers={"Referer": NSE_SHAREHOLDING_PAGE, "Accept": "*/*"},
        )
        if response.status_code in _REDIRECTS:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("NSE redirect omitted Location header")
            current = urljoin(current, location)
            # Validate the target before a second network request.
            validate_official_download_url(current)
            continue
        response.raise_for_status()
        validate_official_download_url(response.url or current)
        return response
    raise ValueError("NSE redirect limit exceeded")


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
    # NSE's edge sometimes returns 403 to the root page while still allowing
    # the API after a page-level cookie warm-up. Try the relevant filing page
    # and a market-data page; do not abort before attempting the API itself.
    bootstrap_urls = (
        NSE_SHAREHOLDING_PAGE,
        "https://www.nseindia.com/market-data/live-equity-market",
        "https://www.nseindia.com/",
    )
    for bootstrap_url in bootstrap_urls:
        try:
            response = session.get(bootstrap_url, timeout=timeout)
            status = response.status_code
            final_url = response.url
            response.close()
            validate_official_download_url(final_url)
            if status < 400:
                break
        except requests.RequestException:
            continue
    return session


def fetch_shareholding_filing_index(symbol: str, segment: str = "equities",
                                    session: requests.Session | None = None,
                                    timeout: int = 30) -> dict:
    """Return filings for an exact NSE ticker; discard missing/conflicting symbols."""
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
            allow_redirects=False,
        )
        if response.status_code in _REDIRECTS:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("NSE shareholding API redirect omitted Location")
            target = urljoin(NSE_SHAREHOLDING_API, location)
            redirect = _get_official(client, target, timeout=timeout)
            response = redirect
        response.raise_for_status()
        validate_official_download_url(response.url or NSE_SHAREHOLDING_API)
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
            if response_symbol != ticker:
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
    """Download one XBRL from the validated NSE host allowlist."""
    url = str(filing.get("xbrl_url") or "").strip()
    validate_official_download_url(url)
    own_session = session is None
    client = session or make_nse_session(timeout)
    try:
        response = _get_official(client, url, timeout=timeout, stream=True)
        try:
            length = response.headers.get("Content-Length")
            if length and int(length) > max_bytes:
                raise ValueError("Shareholding XBRL exceeds configured size limit")
            chunks, total = [], 0
            for chunk in response.iter_content(chunk_size=128 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Shareholding XBRL exceeds configured size limit")
                chunks.append(chunk)
            payload = b"".join(chunks)
            stripped = payload.lstrip()
            if not (stripped.startswith(b"<?xml") or stripped.startswith(b"<xbrl") or stripped.startswith(b"<xbrli:xbrl")):
                raise ValueError("NSE shareholding download is not an XBRL/XML document")
            return payload
        finally:
            response.close()
    finally:
        if own_session:
            client.close()
