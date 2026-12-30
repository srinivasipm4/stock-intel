"""One-request retry of a previously index-verified HDFC Bank NSE XBRL file.

The filing-index record and URL were captured in the prior successful NSE
index lookup. This retry deliberately bypasses the index endpoint (which
returned HTTP 403 on the latest run) and makes exactly one GET to that
previously verified, same-host NSE archive file. It is parser/identity
validation only, not provider reconciliation or financial analysis.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import requests

from financial_facts import extract_xbrl_facts, validate_xbrl_result

SOURCE_URL = (
    "https://nsearchives.nseindia.in/corporate/xbrl/"
    "INTEGRATED_FILING_BANKING_1740913_17102026054812_WEB.xml"
)
EXPECTED_ENTITY_ID = "500180"
EXPECTED_ENTITY_SCHEME = "http://www.sebi.gov.in/in-capmkt/ScripCode"
EXPECTED_PERIOD = {"startdate": "2026-07-01", "enddate": "2026-09-30"}
EXPECTED_SCHEMA = "in-capmkt-ent-2026-01-31.xsd"
EXPECTED_METADATA = {
    "symbol": "HDFCBANK",
    "isin": "INE040A01034",
    "natureofreportstandaloneconsolidated": "Consolidated",
}
MAX_INSTANCE_BYTES = 12 * 1024 * 1024
HEADERS = {
    "User-Agent": "IndianStockIntelligence/1.0 (+read-only NSE XBRL validation)",
    "Accept": "application/xml,text/xml,*/*",
    "Referer": "https://www.nseindia.in/companies-listing/corporate-integrated-filing",
}



def _reporting_period_catalog(facts: dict) -> tuple[list[dict], dict]:
    """Capture compact fact/context detail for the verified Q2 filing period."""
    period_end = EXPECTED_PERIOD["enddate"]
    contexts = facts.get("contexts", {})
    context_catalog = {
        context_ref: {
            "entity": context.get("entity"),
            "entity_scheme": context.get("entity_scheme"),
            "period": context.get("period", {}),
            "period_class": context.get("period_class"),
            "dimensions": context.get("dimensions", []),
        }
        for context_ref, context in contexts.items()
        if (
            (context.get("period") or {}).get("enddate") == period_end
            or (context.get("period") or {}).get("instant") == period_end
        )
    }
    catalog = []
    for fact in facts.get("facts", []):
        if fact.get("context_ref") not in context_catalog:
            continue
        catalog.append({
            "concept": fact.get("concept"),
            "concept_qname": fact.get("concept_qname"),
            "context_ref": fact.get("context_ref"),
            "normalized_value": fact.get("normalized_value"),
            "unit": fact.get("unit", []),
            "unit_is_divide": bool(fact.get("unit_is_divide")),
            "unit_numerator": fact.get("unit_numerator", []),
            "unit_denominator": fact.get("unit_denominator", []),
            "period_class": fact.get("period_class"),
            "period": fact.get("period", {}),
            "dimensions": fact.get("dimensions", []),
            "decimals": fact.get("decimals", ""),
            "normalization_error": fact.get("normalization_error", ""),
        })
    catalog.sort(key=lambda item: (
        str(item.get("concept") or ""),
        str(item.get("context_ref") or ""),
        json.dumps(item.get("dimensions", []), sort_keys=True),
    ))
    return catalog, context_catalog


def run_probe(session=None) -> dict:
    report = {
        "mode": "read_only_hdfcbank_cached_nse_xbrl_retry",
        "validation_scope": (
            "cached_index_verified_raw_file_transport_parser_issuer_period_taxonomy; "
            "no provider comparison or financial statement arithmetic"
        ),
        "source_url": SOURCE_URL,
        "filing_index_evidence": {
            "source": "NSE Integrated Filing- Financials index response from the prior run",
            "index_requeried": False,
            "matched_company": "HDFC Bank Limited",
            "matched_symbol": "HDFCBANK",
            "matched_period_end": "30-SEP-2026",
            "matched_basis": "Consolidated",
            "matched_scrip_code": EXPECTED_ENTITY_ID,
            "matched_isin": "INE040A01034",
            "raw_xbrl_url_was_returned_by_index": True,
        },
        "expected_entity_id": EXPECTED_ENTITY_ID,
        "expected_entity_scheme": EXPECTED_ENTITY_SCHEME,
        "expected_period": EXPECTED_PERIOD,
        "expected_schema": EXPECTED_SCHEMA,
        "provider_api_calls": 0,
        "sheets_accessed": False,
        "telegram_accessed": False,
        "retry_count": 0,
        "request_count": 0,
        "transport_status": "not_started",
        "parser_status": "not_run",
        "issuer_and_period_status": "not_run",
        "financial_reconciliation_status": "not_attempted",
        "overall_status": "not_run",
    }

    active_session = session or requests.Session()
    try:
        response = active_session.get(
            SOURCE_URL,
            headers=HEADERS,
            timeout=25,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        report["request_count"] = 1
        report["transport_status"] = "unavailable"
        report["transport_error"] = type(exc).__name__
        report["blocker"] = "The previously indexed NSE XML URL was unreachable; no retry was attempted."
        return report

    report["request_count"] = 1
    report["http_status"] = response.status_code
    report["download_bytes"] = len(response.content)
    if response.status_code in {301, 302, 303, 307, 308}:
        report["transport_status"] = "redirect_blocked"
        report["blocker"] = "NSE returned a redirect; it was not followed."
        return report
    if response.status_code != 200:
        report["transport_status"] = "unavailable"
        report["blocker"] = "Previously indexed NSE XML URL did not return HTTP 200; no retry was attempted."
        return report
    if not response.content:
        report["transport_status"] = "empty_response"
        report["blocker"] = "NSE returned an empty response."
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
    report["company_name_evidence"] = {
        "source": "previous NSE filing-index cmName field",
        "value": "HDFC Bank Limited",
        "status": "verified_in_index_not_present_in_raw_xml",
    }

    report["fact_catalog_scope"] = (
        "all numeric facts whose reporting period ends on 2026-09-30, "
        "including dimensioned facts; values remain in their XBRL units"
    )
    report["fact_catalog"], report["period_context_catalog"] = (
        _reporting_period_catalog(facts)
    )
    report["fact_catalog_count"] = len(report["fact_catalog"])
    report["period_context_count"] = len(report["period_context_catalog"])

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
    report["overall_status"] = (
        "passed"
        if report["transport_status"] == "passed"
        and report["parser_status"] == "passed"
        and valid
        else "failed"
    )
    return report


if __name__ == "__main__":
    result = run_probe()
    output = Path("hdfcbank-cached-xbrl-retry.json")
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    if result.get("fact_catalog"):
        print(
            "HDFCBANK_FACT_CATALOG="
            + json.dumps({
                "file_sha256": result.get("file_sha256"),
                "facts": result["fact_catalog"],
                "contexts": result["period_context_catalog"],
            }, separators=(",", ":"))
        )
    for key in (
        "transport_status",
        "parser_status",
        "issuer_and_period_status",
        "overall_status",
    ):
        print(f"HDFCBANK_CACHED_RETRY_{key.upper()}={result.get(key, 'not_run').upper()}")
    if result.get("overall_status") != "passed":
        raise SystemExit(1)
