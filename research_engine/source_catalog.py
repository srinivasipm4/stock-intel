"""Source catalogue and safe retrieval for official Indian-market data files."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit
import requests


@dataclass(frozen=True)
class SourceDescriptor:
    name: str
    exchange: str
    dataset: str
    landing_page: str
    retrieval_mode: str
    notes: str


OFFICIAL_SOURCES = (
    SourceDescriptor(
        "NSE UDiFF Common Bhavcopy Final", "NSE", "regular_equity_eod",
        "https://www.nseindia.com/all-reports-equity-market",
        "dynamic_exchange_download",
        "Resolve the dated download link from the official reports catalogue; do not hard-code legacy CSV URLs.",
    ),
    SourceDescriptor(
        "NSE SME Bhavcopy", "NSE", "sme_eod",
        "https://www.nseindia.com/all-reports-equity-market",
        "dynamic_exchange_download",
        "Check series SM and retain ISIN and trade date from the dated official file.",
    ),
    SourceDescriptor(
        "NSE Security Deliverable Data", "NSE", "delivery",
        "https://www.nseindia.com/all-reports-equity-market",
        "dynamic_exchange_download",
        "Delivery fields may be a separate report; join by symbol, series, ISIN and trade date.",
    ),
    SourceDescriptor(
        "BSE Equity EOD", "BSE", "regular_and_sme_eod",
        "https://www.bseindia.com/markets/MarketInfo/BhavCopy.aspx",
        "manual_terms_and_download_verification",
        "Use only an officially permitted download route; do not assume automated free access.",
    ),
    SourceDescriptor(
        "NSE Shareholding Pattern", "NSE", "quarterly_ownership_xbrl",
        "https://www.nseindia.com/companies-listing/corporate-filings-shareholding-pattern",
        "filing_download",
        "Extract filing period, issuer identity, taxonomy concepts, units and dimensions.",
    ),
)


def _allowed_host(host: str) -> bool:
    value = (host or "").lower().rstrip(".")
    return value == "nseindia.com" or value.endswith(".nseindia.com") or value == "bseindia.com" or value.endswith(".bseindia.com")


def validate_official_download_url(url: str) -> None:
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or not _allowed_host(parts.hostname or ""):
        raise ValueError("Only HTTPS NSE/BSE official download URLs are allowed")


def download_official_file(url: str, *, timeout: int = 30,
                           max_bytes: int = 100 * 1024 * 1024) -> bytes:
    """Download a user/discovery-supplied official URL; no endpoint guessing."""
    validate_official_download_url(url)
    response = requests.get(
        url, timeout=timeout,
        headers={"User-Agent": "Mozilla/5.0 StockIntelResearch/0.1"},
        allow_redirects=True,
    )
    response.raise_for_status()
    final_url = response.url
    validate_official_download_url(final_url)
    content = response.content
    if len(content) > max_bytes:
        raise ValueError("Official download exceeds configured maximum size")
    if not content:
        raise ValueError("Official download returned an empty response")
    return content
