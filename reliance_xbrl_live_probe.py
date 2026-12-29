"""One-shot read-only validation of the actual NSE Reliance XBRL instance."""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import requests

from financial_facts import extract_xbrl_facts, validate_xbrl_result

URL = (
    "https://nsearchives.nseindia.com/corporate/xbrl/"
    "INTEGRATED_FILING_INDAS_1750537_30102026093254_WEB.xml"
)
EXPECTED_ENTITY_ID = "500325"
EXPECTED_ENTITY_SCHEME = "http://www.sebi.gov.in/in-capmkt/ScripCode"
EXPECTED_METADATA = {
    "symbol": "RELIANCE",
    "isin": "INE002A01018",
    "nameofthecompany": "RELIANCE INDUSTRIES LIMITED",
    "levelofrounding": "Crores",
    "natureofreportstandaloneconsolidated": "Consolidated",
    "typeofreportingperiod": "Quarterly",
    "reportingquarter": "Second quarter",
}
MAX_INSTANCE_BYTES = 12 * 1024 * 1024
HEADERS = {
    "User-Agent": "IndianStockIntelligence/1.0 (+read-only NSE XBRL validation)",
    "Accept": "application/xml,text/xml,*/*",
}


def _fact_value(result: dict, concept: str, context_ref: str) -> Decimal | None:
    matches = [
        fact for fact in result.get("facts", [])
        if fact.get("concept") == concept.casefold()
        and fact.get("context_ref") == context_ref
    ]
    if len(matches) != 1:
        return None
    return Decimal(matches[0]["normalized_value"])


def _reconcile(result: dict) -> dict:
    checks = {}
    for context_ref in ("OneD", "FourD"):
        revenue = _fact_value(result, "RevenueFromOperations", context_ref)
        other_income = _fact_value(result, "OtherIncome", context_ref)
        income = _fact_value(result, "Income", context_ref)
        expenses = _fact_value(result, "Expenses", context_ref)
        pbt = _fact_value(result, "ProfitBeforeTax", context_ref)
        current_tax = _fact_value(result, "CurrentTax", context_ref)
        deferred_tax = _fact_value(result, "DeferredTax", context_ref)
        tax = _fact_value(result, "TaxExpense", context_ref)
        continuing_pat = _fact_value(
            result, "ProfitLossForPeriodFromContinuingOperations", context_ref
        )
        associates = _fact_value(
            result,
            "ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod",
            context_ref,
        )
        pat = _fact_value(result, "ProfitLossForPeriod", context_ref)

        required = (
            revenue, other_income, income, expenses, pbt, current_tax,
            deferred_tax, tax, continuing_pat, associates, pat,
        )
        if any(value is None for value in required):
            checks[context_ref] = {
                "status": "incomplete",
                "reason": "One or more reconciliation concepts are missing or duplicated.",
            }
            continue

        equations = {
            "income_equals_revenue_plus_other_income": income == revenue + other_income,
            "pbt_equals_income_less_expenses": pbt == income - expenses,
            "tax_equals_current_plus_deferred": tax == current_tax + deferred_tax,
            "pat_includes_associate_profit": pat == continuing_pat + associates,
        }
        checks[context_ref] = {
            "status": "passed" if all(equations.values()) else "failed",
            "equations": equations,
        }

    # Cash-flow values are reported cumulatively for the half-year context.
    cfo = _fact_value(result, "CashFlowsFromUsedInOperatingActivities", "FourD")
    cfi = _fact_value(result, "CashFlowsFromUsedInInvestingActivities", "FourD")
    cff = _fact_value(result, "CashFlowsFromUsedInFinancingActivities", "FourD")
    net_change = _fact_value(result, "IncreaseDecreaseInCashAndCashEquivalents", "FourD")
    if all(value is not None for value in (cfo, cfi, cff, net_change)):
        passed = cfo + cfi + cff == net_change
        checks["FourD_cash_flow"] = {
            "status": "passed" if passed else "failed",
            "equations": {"net_change_equals_operating_plus_investing_plus_financing": passed},
        }
    else:
        checks["FourD_cash_flow"] = {
            "status": "incomplete",
            "reason": "Cash flow total concepts are missing or duplicated.",
        }
    return checks


def _headline_metrics(result: dict) -> dict:
    fields = {
        "revenue_from_operations": "RevenueFromOperations",
        "other_income": "OtherIncome",
        "total_income": "Income",
        "total_expenses": "Expenses",
        "profit_before_tax": "ProfitBeforeTax",
        "tax_expense": "TaxExpense",
        "profit_for_period": "ProfitLossForPeriod",
        "basic_eps": "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
    }
    output = {}
    for label, concept in fields.items():
        quarter = _fact_value(result, concept, "OneD")
        half_year = _fact_value(result, concept, "FourD")
        divisor = Decimal("10000000") if label != "basic_eps" else Decimal("1")
        output[label] = {
            "q2_fy27": str(quarter / divisor) if quarter is not None else None,
            "h1_fy27": str(half_year / divisor) if half_year is not None else None,
            "unit": "INR crore" if label != "basic_eps" else "INR/share",
        }
    return output


def run_probe(session=None) -> dict:
    report = {
        "mode": "read_only_nse_reliance_raw_xbrl_validation",
        "source_url": URL,
        "expected_entity_id": EXPECTED_ENTITY_ID,
        "expected_entity_scheme": EXPECTED_ENTITY_SCHEME,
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
        report["blocker"] = "The direct NSE XML endpoint could not be reached; no retry was attempted."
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
    report["dimensions_present"] = sum(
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
        expected_period={"startdate": "2026-07-01", "enddate": "2026-09-30"},
        expected_schema_refs={"in-capmkt-ent-2026-01-31.xsd"},
    )
    report["issuer_and_period_status"] = "passed" if valid else "failed"
    report["issuer_and_period_message"] = reason

    if valid:
        reconciliations = _reconcile(facts)
        report["reconciliations"] = reconciliations
        report["reconciliation_status"] = (
            "passed"
            if reconciliations and all(x.get("status") == "passed" for x in reconciliations.values())
            else "failed"
        )
        report["headline_metrics"] = _headline_metrics(facts)
        report["quarter_context"] = facts["contexts"].get("OneD", {})
        report["half_year_context"] = facts["contexts"].get("FourD", {})
    else:
        report["reconciliation_status"] = "not_run"

    return report


if __name__ == "__main__":
    result = run_probe()
    output = Path("reliance-xbrl-live-validation.json")
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    print("RELIANCE_TRANSPORT=" + result["transport_status"].upper())
    print("RELIANCE_PARSER=" + result["parser_status"].upper())
    print("RELIANCE_ISSUER_PERIOD=" + result["issuer_and_period_status"].upper())
    print("RELIANCE_RECONCILIATION=" + result["reconciliation_status"].upper())
    if result["transport_status"] == "passed" and (
        result["parser_status"] != "passed"
        or result["issuer_and_period_status"] != "passed"
        or result["reconciliation_status"] != "passed"
    ):
        raise SystemExit(1)
