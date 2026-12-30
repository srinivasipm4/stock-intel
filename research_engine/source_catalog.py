"""Source catalogue and safe retrieval for official Indian-market data files."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO
from urllib.parse import urljoin, urlsplit
import zipfile
import gzip
import re
import os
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
        "manual_local_import_until_automation_permission_confirmed",
        "Use the UDiFF final ZIP naming convention; validate the ZIP and CSV headers before use.",
    ),
    SourceDescriptor(
        "NSE SME Bhavcopy", "NSE", "sme_eod",
        "https://www.nseindia.in/all-reports",
        "manual_local_import_until_automation_permission_confirmed",
        "Use the SME report route; verify the file date and SME series in the returned CSV.",
    ),
    SourceDescriptor(
        "NSE MII Security Master", "NSE", "security_master",
        "https://www.nseindia.in/all-reports",
        "manual_local_import_until_automation_permission_confirmed",
        "Daily MII security master; preserve active dates, segment, symbol and ISIN.",
    ),
    SourceDescriptor(
        "NSE Security Deliverable Data", "NSE", "delivery",
        "https://www.nseindia.in/all-reports",
        "manual_local_import_until_automation_permission_confirmed",
        "Full Bhavcopy includes delivery quantity and delivery percentage; join by symbol, series, ISIN and trade date.",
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
        or value == "nseindia.com" or value.endswith(".nseindia.com")
    )


def _validate_official_url_syntax(url: str):
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
        raise ValueError("Official download URL must use HTTPS without credentials or a nonstandard port")
    if not _allowed_host(parts.hostname or ""):
        raise ValueError(
            "Official file links must use an allowlisted NSE host. "
            "BSE files require manual import until automation terms or a data licence are confirmed."
        )
    return parts


def validate_official_download_url(url: str) -> None:
    _validate_official_url_syntax(url)
    permission_reference = os.getenv("NSE_AUTOMATION_PERMISSION_REFERENCE", "").strip()
    if not permission_reference:
        raise PermissionError(
            "NSE direct automated collection is disabled by default. "
            "Use a manually downloaded official file, or set "
            "NSE_AUTOMATION_PERMISSION_REFERENCE only after obtaining express written permission."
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
        "sme_eod": ("sme - bhavcopy", "sme bhavcopy", "sme - bhavcopy file", "sme bhavcopy file"),
        "delivery": ("security-wise delivery", "security deliverable"),
        "security_master": ("cm - mii - security file", "mii - security file", "security file"),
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
                    # Parsing a saved catalogue page is local-only; permission
                    # is checked later when a caller fetches the discovered URL.
                    _validate_official_url_syntax(href)
                except ValueError:
                    continue
                found.append({"dataset": dataset, "label": label, "url": href})
    unique = {(item["dataset"], item["url"]): item for item in found}
    return list(unique.values())


def download_official_file(url: str, *, timeout: int = 30,
                           max_bytes: int = 100 * 1024 * 1024) -> bytes:
    """Download official NSE files with redirect validation and streaming limits."""
    current_url = url
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/csv, application/zip, application/gzip, */*",
        "Accept-Language": "en-IN,en;q=0.9",
        "Referer": "https://www.nseindia.in/all-reports",
    }
    for _ in range(6):
        validate_official_download_url(current_url)
        response = requests.get(
            current_url, timeout=timeout, headers=headers,
            allow_redirects=False, stream=True,
        )
        try:
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                if not location:
                    raise ValueError("Official download redirect omitted its Location header")
                current_url = urljoin(current_url, location)
                # Validate the target before the next request.
                validate_official_download_url(current_url)
                continue
            response.raise_for_status()
            validate_official_download_url(response.url or current_url)
            length = response.headers.get("Content-Length")
            if length and int(length) > max_bytes:
                raise ValueError("Official download exceeds configured maximum size")
            chunks, total = [], 0
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Official download exceeds configured maximum size")
                chunks.append(chunk)
            payload = b"".join(chunks)
            if not payload:
                raise ValueError("Official download returned an empty response")
            return payload
        finally:
            response.close()
    raise ValueError("Official download exceeded the maximum redirect count")


NSE_REPORT_PATTERNS = {
    # UDiFF common bhavcopy final. Filename pattern corroborated by NSE's
    # current All Reports catalogue and NSE's dated daily report listing.
    "udiff_eod": "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip",
    # Current SME report pattern as exposed by the NSE All Reports catalogue.
    "sme_eod": "https://nsearchives.nseindia.com/archives/sme/sme{ddmmyyyy}.csv",
    # Daily MII security master filename published by NSE circular MSD60315.
    "security_master": "https://nsearchives.nseindia.com/content/cm/NSE_CM_security_{ddmmyyyy}.csv.gz",
    # NSE catalogue entry "Full Bhavcopy and Security Deliverable data".
    "full_bhavcopy": "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv",
}


def build_nse_report_url(dataset: str, trade_date: date) -> str:
    """Build a dated URL only for a known official NSE report convention."""
    if dataset not in NSE_REPORT_PATTERNS:
        raise ValueError(f"Unsupported NSE report dataset: {dataset}")
    if not isinstance(trade_date, date):
        raise TypeError("trade_date must be a datetime.date")
    return NSE_REPORT_PATTERNS[dataset].format(
        yyyymmdd=trade_date.strftime("%Y%m%d"),
        ddmmyyyy=trade_date.strftime("%d%m%Y"),
    )


def validate_nse_report_payload(dataset: str, payload: bytes) -> dict:
    """Reject HTML/error pages and wrong file types before parsing."""
    if not payload:
        raise ValueError("Empty NSE report response")
    if payload.lstrip().startswith((b"<html", b"<!DOCTYPE", b"<?xml")):
        raise ValueError("NSE returned HTML/XML instead of the requested report")
    if dataset == "udiff_eod":
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            csv_members = [n for n in archive.namelist() if n.lower().endswith(".csv")]
            if not csv_members:
                raise ValueError("UDiFF ZIP contains no CSV member")
            first = archive.read(csv_members[0])[:8192].decode("utf-8-sig", errors="replace")
            required = {"TradDt", "TckrSymb", "SctySrs", "ISIN", "ClsPric"}
            headers = set(first.splitlines()[0].split(",")) if first.splitlines() else set()
            if not required.issubset(headers):
                raise ValueError("UDiFF CSV does not contain the expected identity and price columns")
            return {"format": "zip_csv", "members": csv_members, "headers": sorted(headers)}
    if dataset == "security_master":
        if payload[:2] != b"\x1f\x8b":
            raise ValueError("Security master response is not gzip")
        return {"format": "gzip_csv"}
    if dataset in {"sme_eod", "full_bhavcopy"}:
        sample = payload[:8192].decode("utf-8-sig", errors="replace")
        first_line = sample.splitlines()[0] if sample.splitlines() else ""
        headers = {x.strip().strip('"').lower() for x in first_line.split(",")}
        if not headers or not ({"symbol", "tckrsymb", "sc_code"} & headers):
            raise ValueError("NSE CSV is missing expected security identity columns")
        return {"format": "csv", "headers": sorted(headers)}
    raise ValueError(f"No payload validator for dataset: {dataset}")




def _fetch_nse_json(url: str, *, timeout: int = 30,
                   max_bytes: int = 20 * 1024 * 1024) -> dict:
    """Fetch NSE JSON with redirect allowlisting and a bounded response body."""
    current_url = url
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-IN,en;q=0.9",
        "Referer": "https://www.nseindia.com/all-reports",
    }
    for _ in range(6):
        validate_official_download_url(current_url)
        response = requests.get(
            current_url, timeout=timeout, headers=headers,
            allow_redirects=False, stream=True,
        )
        try:
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                if not location:
                    raise ValueError("NSE JSON redirect omitted Location header")
                current_url = urljoin(current_url, location)
                validate_official_download_url(current_url)
                continue
            response.raise_for_status()
            validate_official_download_url(response.url or current_url)
            length = response.headers.get("Content-Length")
            if length and int(length) > max_bytes:
                raise ValueError("NSE JSON response exceeds configured size limit")
            parts, total = [], 0
            for chunk in response.iter_content(chunk_size=128 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("NSE JSON response exceeds configured size limit")
                parts.append(chunk)
            payload = b"".join(parts)
            if not payload:
                raise ValueError("NSE JSON response is empty")
            import json
            try:
                return json.loads(payload.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ValueError("NSE endpoint returned invalid JSON") from exc
        finally:
            response.close()
    raise ValueError("NSE JSON request exceeded maximum redirects")


def download_nse_daily_report(dataset: str, as_of_date: date,
                              lookback_days: int = 10,
                              timeout: int = 30) -> dict:
    """Use NSE's daily-reports metadata API for SME and MII security files.

    The API exposes CurrentDay and PreviousDay file metadata, including the
    official file path/name and trading date. This is more reliable than
    guessing archive paths or scraping client-rendered report-page HTML.
    """
    if dataset not in {"sme_eod", "security_master"}:
        raise ValueError("Daily-reports API supports SME EOD and security master only")
    if lookback_days < 0:
        raise ValueError("lookback_days must not be negative")
    segment = "sme" if dataset == "sme_eod" else "CM"
    api_url = f"https://www.nseindia.com/api/daily-reports?key={segment}"
    metadata = _fetch_nse_json(api_url, timeout=timeout)
    earliest = date.fromordinal(as_of_date.toordinal() - lookback_days)
    candidates = []
    for bucket in ("CurrentDay", "PreviousDay"):
        for item in metadata.get(bucket, []) or []:
            label = str(item.get("displayName") or item.get("fileKey") or "")
            normalized = label.lower()
            if dataset == "sme_eod":
                matches_dataset = "sme" in normalized and "bhavcopy" in normalized
            else:
                matches_dataset = "mii" in normalized and "security" in normalized
                if "bse exclusive" in normalized:
                    matches_dataset = False
                if "nse listed securities" not in normalized and matches_dataset:
                    # Some API versions omit the qualifier; keep a candidate
                    # only if no explicit BSE-exclusive label is present.
                    matches_dataset = True
            if not matches_dataset:
                continue
            raw_date = str(item.get("tradingDate") or "").strip()
            parsed_date = None
            for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d"):
                try:
                    parsed_date = datetime.strptime(raw_date, fmt).date()
                    break
                except ValueError:
                    continue
            if not parsed_date or not earliest <= parsed_date <= as_of_date:
                continue
            file_path = str(item.get("filePath") or "").strip()
            file_name = str(item.get("fileActlName") or "").strip()
            if not file_path or not file_name:
                continue
            url = file_path.rstrip("/") + "/" + file_name
            candidates.append((parsed_date, label, item, url))
    if not candidates:
        raise FileNotFoundError(
            f"NSE daily-reports API returned no {dataset} file between "
            f"{earliest.isoformat()} and {as_of_date.isoformat()}; "
            f"available keys: {sorted(metadata.keys())}"
        )
    report_date, label, item, url = max(candidates, key=lambda value: value[0])
    payload = download_official_file(url, timeout=timeout)
    validation = validate_nse_report_payload(dataset, payload)
    return {
        "dataset": dataset, "trade_date": report_date.isoformat(),
        "url": url, "label": label, "file_key": item.get("fileKey"),
        "byte_count": len(payload), "validation": validation, "content": payload,
    }


def download_latest_nse_catalogue_report(dataset: str, as_of_date: date,
                                         lookback_days: int = 10,
                                         timeout: int = 30) -> dict:
    """Discover dated SME/security-master links from NSE's live All Reports page.

    This avoids relying on undocumented archive-directory guesses for these
    reports. The report date is parsed from the discovered filename.
    """
    if dataset not in {"sme_eod", "security_master"}:
        raise ValueError("Catalogue discovery supports SME EOD and security master only")
    if lookback_days < 0:
        raise ValueError("lookback_days must not be negative")
    landing_url = "https://nseindia.in/all-reports?type=-"
    validate_official_download_url(landing_url)
    response = requests.get(
        landing_url, timeout=timeout,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-IN,en;q=0.9",
        },
    )
    response.raise_for_status()
    links = discover_nse_report_links(response.content)
    earliest = as_of_date.fromordinal(as_of_date.toordinal() - lookback_days)
    candidates = []
    for item in links:
        if item.get("dataset") != dataset:
            continue
        if dataset == "security_master" and "nse listed securities" not in item.get("label", "").lower():
            continue
        for token in re.findall(r"(?<!\d)\d{8}(?!\d)", item.get("url", "")):
            parsed = None
            for fmt in ("%d%m%Y", "%Y%m%d"):
                try:
                    parsed = datetime.strptime(token, fmt).date()
                    break
                except ValueError:
                    continue
            if parsed and earliest <= parsed <= as_of_date:
                candidates.append((parsed, item))
    if not candidates:
        raise FileNotFoundError(
            f"No dated {dataset} link found on NSE All Reports page "
            f"between {earliest.isoformat()} and {as_of_date.isoformat()}; "
            f"discovered {len(links)} report links"
        )
    report_date, selected = max(candidates, key=lambda pair: pair[0])
    payload = download_official_file(selected["url"], timeout=timeout)
    validation = validate_nse_report_payload(dataset, payload)
    return {
        "dataset": dataset, "trade_date": report_date.isoformat(),
        "url": selected["url"], "label": selected["label"],
        "byte_count": len(payload), "validation": validation, "content": payload,
    }


def download_nse_report(dataset: str, trade_date: date, *,
                        timeout: int = 30,
                        max_bytes: int = 100 * 1024 * 1024) -> dict:
    """Download and validate one official dated NSE report."""
    url = build_nse_report_url(dataset, trade_date)
    payload = download_official_file(url, timeout=timeout, max_bytes=max_bytes)
    validation = validate_nse_report_payload(dataset, payload)
    return {"dataset": dataset, "trade_date": trade_date.isoformat(),
            "url": url, "byte_count": len(payload),
            "validation": validation, "content": payload}
