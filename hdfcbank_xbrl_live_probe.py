"""One-shot, read-only HDFC Bank NSE raw XBRL parser/identity validation.

This is parser coverage only. It does not compare provider values or infer
bank-specific financial statement concepts.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

from financial_facts import extract_xbrl_facts, validate_xbrl_result

LISTING_API_URL = "https://www.nseindia.in/api/integrated-filing-results"
LISTING_PAGE_URL = "https://www.nseindia.in/companies-listing/corporate-integrated-filing"
ARCHIVE_BASE_URL = "https://nsearchives.nseindia.in"
ALLOWED_ARCHIVE_HOSTS = {"nsearchives.nseindia.in", "nsearchives.nseindia.com"}

EXPECTED_SYMBOL = "HDFCBANK"
EXPECTED_COMPANY = "HDFC BANK LIMITED"
EXPECTED_ENTITY_ID = "500180"
EXPECTED_ENTITY_SCHEME = "http://www.sebi.gov.in/in-capmkt/ScripCode"
EXPECTED_ISIN = "INE040A01034"
EXPECTED_PERIOD = {"startdate": "2026-07-01", "enddate": "2026-09-30"}
EXPECTED_PERIOD_END_API = "30-Sep-2026"
EXPECTED_SCHEMA = "in-capmkt-ent-2026-01-31.xsd"
EXPECTED_METADATA = {
    "symbol": EXPECTED_SYMBOL,
    "isin": EXPECTED_ISIN,
    "natureofreportstandaloneconsolidated": "Consolidated",
}
MAX_INSTANCE_BYTES = 12 * 1024 * 1024
HEADERS = {
    "User-Agent": "IndianStockIntelligence/1.0 (+read-only NSE XBRL validation)",
    "Accept": "application/json,text/html,application/xml,text/xml,*/*",
    "Referer": LISTING_PAGE_URL,
    "Origin": "https://www.nseindia.in",
}


def _normalise_api_date(value) -> str:
    raw = str(value or "").strip()
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _is_consolidated(value) -> bool:
    return str(value or "").strip().casefold() in {
        "true", "yes", "y", "1", "consolidated",
    }


def _trusted_xbrl_url(value) -> str:
    candidate = urljoin(ARCHIVE_BASE_URL + "/", str(value or "").strip())
    parsed = urlparse(candidate)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ALLOWED_ARCHIVE_HOSTS
        or not parsed.path.lower().endswith((".xml", ".xbrl"))
        or parsed.username
        or parsed.password
    ):
        return ""
    return candidate


def _resolve_xbrl_url(session) -> tuple[str, dict]:
    """Make one index request; require one exact issuer/period/consolidated row."""
    params = {
        "index": "equities",
        "type": "Integrated Filing- Financials",
        "page": 1,
        "size": 20,
        "period_ended": EXPECTED_PERIOD_END_API,
        "symbol": EXPECTED_SYMBOL,
    }
    response = session.get(
        LISTING_API_URL,
        params=params,
        headers=HEADERS,
        timeout=25,
        allow_redirects=False,
    )
    meta = {
        "http_status": response.status_code,
        "request_count": 1,
        "metadata_url": LISTING_API_URL,
        "expected_symbol": EXPECTED_SYMBOL,
        "expected_company": EXPECTED_COMPANY,
        "expected_period_end": EXPECTED_PERIOD_END_API,
        "expected_basis": "consolidated",
    }
    if response.status_code != 200:
        return "", {**meta, "status": "unavailable"}
    try:
        payload = response.json()
    except (ValueError, TypeError):
        return "", {**meta, "status": "invalid_json"}
    rows = payload.get("data", []) if isinstance(payload, dict) else []
    if not isinstance(rows, list):
        return "", {**meta, "status": "invalid_response"}

    matching = [
        row for row in rows
        if isinstance(row, dict)
        and str(row.get("symbol") or "").strip().upper() == EXPECTED_SYMBOL
        and _normalise_api_date(row.get("qe_Date")) == "2026-09-30"
        and _is_consolidated(row.get("consolidated"))
    ]
    meta["matched_record_count"] = len(matching)
    if len(matching) != 1:
        return "", {**meta, "status": "not_unique"}

    row = matching[0]
    meta["matched_company"] = str(row.get("cmName") or "")
    meta["matched_symbol"] = str(row.get("symbol") or "")
    meta["matched_period_end"] = str(row.get("qe_Date") or "")
    meta["matched_consolidated_flag"] = str(row.get("consolidated") or "")
    meta["xbrl_field_present"] = bool(row.get("xbrl"))
    # The banking instance omits NameOfTheCompany text metadata. Verify the
    # issuer name against the official NSE index row instead; the XML still
    # validates ScripCode, ISIN, symbol, basis, period and taxonomy.
    if " ".join(meta["matched_company"].split()).casefold() != EXPECTED_COMPANY.casefold():
        return "", {**meta, "status": "company_name_mismatch"}
    url = _trusted_xbrl_url(row.get("xbrl"))
    if not url:
        return "", {**meta, "status": "untrusted_or_missing_xbrl_url"}
    return url, {**meta, "status": "passed"}


def run_probe(session=None) -> dict:
    report = {
        "mode": "read_only_nse_hdfcbank_raw_xbrl_parser_validation",
        "validation_scope": (
            "issuer_identity_reporting_period_taxonomy_and_parser_only; "
            "no provider comparison or financial statement arithmetic"
        ),
        "listing_api_url": LISTING_API_URL,
        "expected_symbol": EXPECTED_SYMBOL,
        "expected_entity_id": EXPECTED_ENTITY_ID,
        "expected_isin": EXPECTED_ISIN,
        "expected_entity_scheme": EXPECTED_ENTITY_SCHEME,
        "expected_period": EXPECTED_PERIOD,
        "provider_api_calls": 0,
        "sheets_accessed": False,
        "telegram_accessed": False,
        "retry_count": 0,
        "request_count": 0,
        "metadata_status": "not_started",
        "transport_status": "not_started",
        "parser_status": "not_run",
        "issuer_and_period_status": "not_run",
        "financial_reconciliation_status": "not_attempted",
    }
    active_session = session or requests.Session()
    try:
        xbrl_url, metadata = _resolve_xbrl_url(active_session)
    except requests.RequestException as exc:
        report["metadata_status"] = "unavailable"
        report["metadata_error"] = type(exc).__name__
        report["request_count"] = 1
        report["blocker"] = "NSE filing index could not be reached; no retry was attempted."
        return report

    report["metadata"] = metadata
    report["request_count"] = 1
    report["metadata_status"] = metadata.get("status", "unavailable")
    if not xbrl_url:
        report["transport_status"] = "not_run"
        report["blocker"] = (
            "No unique, verified consolidated NSE XBRL link was returned; "
            "no URL was guessed and no raw-file request was made."
        )
        return report

    report["source_url"] = xbrl_url
    try:
        response = active_session.get(
            xbrl_url,
            headers={**HEADERS, "Accept": "application/xml,text/xml,*/*"},
            timeout=25,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        report["transport_status"] = "unavailable"
        report["transport_error"] = type(exc).__name__
        report["request_count"] = 2
        report["blocker"] = "NSE XBRL file could not be reached; no retry was attempted."
        return report

    report["request_count"] = 2
    report["http_status"] = response.status_code
    report["download_bytes"] = len(response.content)
    if response.status_code in {301, 302, 303, 307, 308}:
        report["transport_status"] = "redirect_blocked"
        report["blocker"] = "NSE archive redirected the raw XBRL link; no redirect was followed."
        return report
    if response.status_code != 200:
        report["transport_status"] = "unavailable"
        report["blocker"] = "NSE XML endpoint did not return HTTP 200; no retry was attempted."
        return report
    if not response.content or len(response.content) > MAX_INSTANCE_BYTES:
        report["transport_status"] = (
            "empty_response" if not response.content else "rejected_oversize"
        )
        report["blocker"] = "NSE XML was empty or exceeded the 12 MB safety limit."
        return report

    report["transport_status"] = "passed"
    report["content_type"] = response.headers.get("Content-Type", "")
    report["file_sha256"] = hashlib.sha256(response.content).hexdigest()

    try:
        facts = extract_xbrl_facts(response.content)
    except Exception as exc:
        report["parser_status"] = "failed"
        report["parser_error"] = type(exc).__name__
        report["reconciliation_status"] = "not_attempted"
        return report

    report["parser_status"] = "passed"
    report["entity_ids"] = facts.get("entity_ids", [])
    report["entity_records"] = facts.get("entity_records", [])
    report["context_count"] = len(facts.get("contexts", {}))
    report["numeric_fact_count"] = len(facts.get("facts", []))
    report["text_metadata_count"] = len(facts.get("text_facts", []))
    report["dimensioned_fact_count"] = sum(
        1 for fact in facts.get("facts", []) if fact.get("is_dimensioned")
    )
    report["schema_refs"] = facts.get("schema_refs", [])
    report["period_classes"] = sorted({
        context.get("period_class", "")
        for context in facts.get("contexts", {}).values()
    })
    report["selected_text_metadata"] = {
        concept: sorted({
            str(item.get("value") or "").strip()
            for item in facts.get("text_facts", [])
            if str(item.get("concept") or "").casefold() == concept
        })
        for concept in sorted(EXPECTED_METADATA)
    }

    valid, reason = validate_xbrl_result(
        facts,
        {EXPECTED_ENTITY_ID},
        expected_entity_schemes={EXPECTED_ENTITY_SCHEME},
        expected_metadata=EXPECTED_METADATA,
        expected_period=EXPECTED_PERIOD,
        expected_schema_refs={EXPECTED_SCHEMA},
    )
    report["issuer_and_period_status"] = "passed" if valid else "failed"
    report["issuer_and_period_message"] = reason
    report["financial_reconciliation_status"] = "not_attempted"
    return report


if __name__ == "__main__":
    result = run_probe()
    output = Path("hdfcbank-xbrl-live-validation.json")
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    for key in (
        "metadata_status",
        "transport_status",
        "parser_status",
        "issuer_and_period_status",
        "financial_reconciliation_status",
    ):
        print(f"HDFCBANK_{key.upper()}={result[key].upper()}")
    if result["transport_status"] == "passed" and (
        result["parser_status"] != "passed"
        or result["issuer_and_period_status"] != "passed"
    ):
        raise SystemExit(1)
