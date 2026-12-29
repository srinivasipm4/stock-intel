"""One-shot, read-only Infosys XBRL validation using NSE's filing index."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

from financial_facts import extract_xbrl_facts, validate_xbrl_result

LISTING_API_URL = "https://www.nseindia.in/api/integrated-filing-results"
LISTING_PAGE_URL = "https://www.nseindia.in/companies-listing/corporate-integrated-filing"
ARCHIVE_BASE_URL = "https://nsearchives.nseindia.in"
ALLOWED_ARCHIVE_HOSTS = {"nsearchives.nseindia.in", "nsearchives.nseindia.com"}
EXPECTED_SYMBOL = "INFY"
EXPECTED_COMPANY = "INFOSYS LIMITED"
EXPECTED_ENTITY_ID = "500209"
EXPECTED_ENTITY_SCHEME = "http://www.sebi.gov.in/in-capmkt/ScripCode"
EXPECTED_ISIN = "INE009A01021"
EXPECTED_PERIOD = {"startdate": "2026-04-01", "enddate": "2026-06-30"}
EXPECTED_PERIOD_END_API = "30-Jun-2026"
EXPECTED_SCHEMA = "in-capmkt-ent-2026-01-31.xsd"
EXPECTED_METADATA = {
    "symbol": EXPECTED_SYMBOL,
    "isin": EXPECTED_ISIN,
    "nameofthecompany": EXPECTED_COMPANY,
    "levelofrounding": "Crores",
    "natureofreportstandaloneconsolidated": "Consolidated",
}
MAX_INSTANCE_BYTES = 12 * 1024 * 1024
HEADERS = {
    "User-Agent": "IndianStockIntelligence/1.0 (+read-only NSE XBRL validation)",
    "Accept": "application/json,text/html,application/xml,text/xml,*/*",
    "Referer": LISTING_PAGE_URL,
    "Origin": "https://www.nseindia.in",
}

# NSE viewer values are INR lakhs. Expected raw facts below are rupees.
EXPECTED_RUPEE_FACTS = {
    "revenuefromoperations": Decimal("482110000000"),
    "otherincome": Decimal("9840000000"),
    "income": Decimal("491950000000"),
    "expenses": Decimal("381670000000"),
    "profitbeforetax": Decimal("110280000000"),
    "currenttax": Decimal("33560000000"),
    "deferredtax": Decimal("-1030000000"),
    "taxexpense": Decimal("32530000000"),
    "profitlossforperiod": Decimal("77750000000"),
}
EXPECTED_EPS = Decimal("19.19")


def _period_matches(fact: dict, period: dict) -> bool:
    actual = fact.get("period") or {}
    return all(actual.get(key) == value for key, value in period.items())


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
    """One metadata request; select one exact consolidated issuer-period entry."""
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
        and _normalise_api_date(row.get("qe_Date")) == "2026-06-30"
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
    # This is a public NSE filing URL, retained in the artifact for diagnosis.
    meta["xbrl_field_value"] = str(row.get("xbrl") or "")
    url = _trusted_xbrl_url(row.get("xbrl"))
    if not url:
        return "", {**meta, "status": "untrusted_or_missing_xbrl_url"}
    return url, {**meta, "status": "passed"}


def _fact_value(result: dict, concept: str, period: dict, ratio_unit=False):
    """Return one unambiguous, non-dimensional fact for the requested period."""
    matches = [
        fact for fact in result.get("facts", [])
        if fact.get("concept") == concept.casefold()
        and _period_matches(fact, period)
        and not fact.get("is_dimensioned")
        and (
            (
                fact.get("unit_is_divide") is True
                and "iso4217:INR" in fact.get("unit_numerator", [])
                and "xbrli:shares" in fact.get("unit_denominator", [])
            )
            if ratio_unit
            else fact.get("unit_is_divide") is False
            and "iso4217:INR" in fact.get("unit", [])
        )
    ]
    if len(matches) != 1:
        return None
    try:
        return Decimal(matches[0]["normalized_value"])
    except Exception:
        return None


def _reconcile(result: dict) -> dict:
    values = {
        concept: _fact_value(result, concept, EXPECTED_PERIOD)
        for concept in EXPECTED_RUPEE_FACTS
    }
    eps = _fact_value(
        result,
        "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
        EXPECTED_PERIOD,
        ratio_unit=True,
    )
    checks = {
        "facts_match_official_nse_viewer": {
            concept: values[concept] == expected
            for concept, expected in EXPECTED_RUPEE_FACTS.items()
        },
        "income_equals_revenue_plus_other_income": (
            values["income"] == values["revenuefromoperations"] + values["otherincome"]
            if all(values[k] is not None for k in ("income", "revenuefromoperations", "otherincome"))
            else False
        ),
        "pbt_equals_income_less_expenses": (
            values["profitbeforetax"] == values["income"] - values["expenses"]
            if all(values[k] is not None for k in ("profitbeforetax", "income", "expenses"))
            else False
        ),
        "tax_equals_current_plus_deferred": (
            values["taxexpense"] == values["currenttax"] + values["deferredtax"]
            if all(values[k] is not None for k in ("taxexpense", "currenttax", "deferredtax"))
            else False
        ),
        "pat_equals_pbt_less_tax": (
            values["profitlossforperiod"] == values["profitbeforetax"] - values["taxexpense"]
            if all(values[k] is not None for k in ("profitlossforperiod", "profitbeforetax", "taxexpense"))
            else False
        ),
        "eps_matches_official_nse_viewer": eps == EXPECTED_EPS,
    }
    flat = {}
    for key, value in checks.items():
        if isinstance(value, dict):
            flat.update({f"{key}.{subkey}": passed for subkey, passed in value.items()})
        else:
            flat[key] = value
    return {
        "status": "passed" if flat and all(flat.values()) else "failed",
        "checks": flat,
        "observed_rupee_facts": {
            key: str(value) if value is not None else None
            for key, value in values.items()
        },
        "observed_eps": str(eps) if eps is not None else None,
    }


def run_probe(session=None) -> dict:
    report = {
        "mode": "read_only_nse_infosys_raw_xbrl_validation",
        "listing_api_url": LISTING_API_URL,
        "expected_symbol": EXPECTED_SYMBOL,
        "expected_entity_id": EXPECTED_ENTITY_ID,
        "expected_entity_scheme": EXPECTED_ENTITY_SCHEME,
        "expected_period": EXPECTED_PERIOD,
        "sheets_accessed": False,
        "telegram_accessed": False,
        "retry_count": 0,
        "request_count": 0,
        "metadata_status": "not_started",
        "transport_status": "not_started",
        "parser_status": "not_run",
        "issuer_and_period_status": "not_run",
        "reconciliation_status": "not_run",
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
        report["blocker"] = "No unique, verified consolidated NSE XBRL link was returned; no URL was guessed."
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
        redirect_url = _trusted_xbrl_url(response.headers.get("Location"))
        report["transport_status"] = "redirect_blocked"
        report["blocker"] = (
            "NSE archive redirected the XBRL link; redirects are not followed automatically."
            if redirect_url else "NSE archive redirect target was not trusted; request stopped."
        )
        return report
    if response.status_code != 200:
        report["transport_status"] = "unavailable"
        report["blocker"] = "NSE XML endpoint did not return HTTP 200; no retry was attempted."
        return report
    if len(response.content) > MAX_INSTANCE_BYTES:
        report["transport_status"] = "rejected_oversize"
        report["blocker"] = "NSE XML exceeded the 12 MB safety limit."
        return report

    report["transport_status"] = "passed"
    report["content_type"] = response.headers.get("Content-Type", "")
    report["file_sha256"] = hashlib.sha256(response.content).hexdigest()

    try:
        facts = extract_xbrl_facts(response.content)
    except Exception as exc:
        report["parser_status"] = "failed"
        report["parser_error"] = type(exc).__name__
        return report

    report["parser_status"] = "passed"
    report["entity_ids"] = facts.get("entity_ids", [])
    report["entity_records"] = facts.get("entity_records", [])
    report["context_count"] = len(facts.get("contexts", {}))
    report["numeric_fact_count"] = len(facts.get("facts", []))
    report["text_metadata_count"] = len(facts.get("text_facts", []))
    report["selected_text_metadata"] = {
        concept: sorted({
            str(item.get("value") or "").strip()
            for item in facts.get("text_facts", [])
            if str(item.get("concept") or "").casefold() == concept
        })
        for concept in sorted(EXPECTED_METADATA)
    }
    raw_rounding = report["selected_text_metadata"].get("levelofrounding", [])
    report["rounding_metadata_comparison"] = {
        "raw_xbrl_value": raw_rounding,
        "nse_viewer_value": "Lakhs",
        "status": (
            "match" if raw_rounding == ["Lakhs"]
            else "mismatch" if raw_rounding
            else "missing"
        ),
        "note": "Raw instance metadata is kept separate from the rendered viewer label.",
    }
    report["schema_refs"] = facts.get("schema_refs", [])
    report["unit_details"] = facts.get("units", {})
    report["dimensioned_fact_count"] = sum(
        1 for fact in facts.get("facts", []) if fact.get("is_dimensioned")
    )
    report["period_classes"] = sorted({
        context.get("period_class", "")
        for context in facts.get("contexts", {}).values()
    })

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

    if valid:
        reconciliation = _reconcile(facts)
        report["reconciliation"] = reconciliation
        report["reconciliation_status"] = reconciliation["status"]
    return report


if __name__ == "__main__":
    result = run_probe()
    output = Path("infosys-xbrl-live-validation.json")
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    print("INFOSYS_METADATA=" + result["metadata_status"].upper())
    print("INFOSYS_TRANSPORT=" + result["transport_status"].upper())
    print("INFOSYS_PARSER=" + result["parser_status"].upper())
    print("INFOSYS_ISSUER_PERIOD=" + result["issuer_and_period_status"].upper())
    print("INFOSYS_RECONCILIATION=" + result["reconciliation_status"].upper())
    if result["transport_status"] == "passed" and (
        result["parser_status"] != "passed"
        or result["issuer_and_period_status"] != "passed"
        or result["reconciliation_status"] != "passed"
    ):
        raise SystemExit(1)
