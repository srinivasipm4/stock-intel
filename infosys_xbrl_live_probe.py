"""One-shot, read-only NSE Infosys Q1 FY27 raw XBRL validation."""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import requests

from financial_facts import extract_xbrl_facts, validate_xbrl_result

# Derived from the official NSE iXBRL viewer record for Infosys' consolidated
# Q1 FY27 filing. Only the same-host raw-instance archive endpoint is fetched.
URL = (
    "https://nsearchives.nseindia.com/corporate/xbrl/"
    "INTEGRATED_FILING_INDAS_177385_23072026174446_WEB.xml"
)
EXPECTED_ENTITY_ID = "500209"
EXPECTED_ENTITY_SCHEME = "http://www.sebi.gov.in/in-capmkt/ScripCode"
EXPECTED_METADATA = {
    "symbol": "INFY",
    "isin": "INE009A01021",
    "nameofthecompany": "INFOSYS LIMITED",
    "levelofrounding": "Lakhs",
    "natureofreportstandaloneconsolidated": "Consolidated",
}
EXPECTED_PERIOD = {"startdate": "2026-04-01", "enddate": "2026-06-30"}
EXPECTED_SCHEMA = "in-capmkt-ent-2026-01-31.xsd"
MAX_INSTANCE_BYTES = 12 * 1024 * 1024
HEADERS = {
    "User-Agent": "IndianStockIntelligence/1.0 (+read-only NSE XBRL validation)",
    "Accept": "application/xml,text/xml,*/*",
}

# Official NSE HTML viewer reports amounts in INR lakhs. The raw XBRL unit is
# INR, so amounts below are the same figures multiplied by 100,000.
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
        "source_url": URL,
        "expected_entity_id": EXPECTED_ENTITY_ID,
        "expected_entity_scheme": EXPECTED_ENTITY_SCHEME,
        "expected_period": EXPECTED_PERIOD,
        "sheets_accessed": False,
        "telegram_accessed": False,
        "retry_count": 0,
        "transport_status": "not_started",
        "parser_status": "not_run",
        "issuer_and_period_status": "not_run",
        "reconciliation_status": "not_run",
    }
    active_session = session or requests.Session()
    try:
        response = active_session.get(URL, headers=HEADERS, timeout=25)
    except requests.RequestException as exc:
        report["transport_status"] = "unavailable"
        report["transport_error"] = type(exc).__name__
        report["blocker"] = "NSE XML endpoint could not be reached; no retry was attempted."
        return report

    report["http_status"] = response.status_code
    report["download_bytes"] = len(response.content)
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
