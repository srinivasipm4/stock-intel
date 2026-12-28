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
        "https://www.nseindia.in/all-reports",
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
        "NSE MII Security Master", "NSE", "security_master",
        "https://www.nseindia.in/all-reports",
        "dynamic_exchange_download",
        "Use dated securities file to map symbols, series and ISIN; store effective dates for corporate actions.",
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
        "manual_import_until_automated_terms_or_licence_confirmed",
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
    return (
        value == "nseindia.in" or value.endswith(".nseindia.in")
        or value == "nseindia.com" or value.endswith(".nseindia.com") or value == "nseindia.in" or value.endswith(".nseindia.in")
    )


def validate_official_download_url(url: str) -> None:
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or not _allowed_host(parts.hostname or ""):
        raise ValueError(
            "Automated file retrieval is enabled only for official NSE hosts. "
            "BSE files require manual import until automation terms or a data licence are confirmed."
        )


def discover_nse_report_links(html_payload: bytes) -> list[dict]:
    """Discover current report links from NSE's public reports page.

    This does not manufacture date-based file paths or assume an obsolete
    filename template. Only explicit HTTPS NSE download links are returned.
    """
    from lxml import html as lxml_html
    document = lxml_html.fromstring(html_payload)
    targets = {
        "regular_eod": ("udiff common bhavcopy final",),
        "sme_eod": ("sme - bhavcopy file", "sme bhavcopy file"),
        "delivery": ("security-wise delivery", "security deliverable"),
        "security_master": ("mii - security file", "security file"),
    }
    found = []
    for anchor in document.xpath("//a[@href]"):
        label = " ".join(anchor.itertext()).strip()
        href = anchor.get("href", "").strip()
        lower = label.lower()
        for dataset, labels in targets.items():
            if any(term in lower for term in labels):
                if href.startswith("//"):
                    href = "https:" + href
                elif href.startswith("/"):
                    href = "https://www.nseindia.in" + href
                try:
                    validate_official_download_url(href)
                except ValueError:
                    continue
                found.append({"dataset": dataset, "label": label, "url": href})
    unique = {(item["dataset"], item["url"]): item for item in found}
    return list(unique.values())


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
