"""One-shot, read-only ADANIPORTS NSE XBRL / saved-provider reconciliation.

The provider values are a sanitized snapshot from the two one-company live
DalalOS/Fincrux pilot runs. This probe makes no provider API calls. It resolves
the exact consolidated NSE filing through the public filing index, downloads
one raw XBRL instance, and independently checks issuer identity, periods,
taxonomy, units, statement values and safe comparison boundaries.
"""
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
EXPECTED_SYMBOL = "ADANIPORTS"
EXPECTED_COMPANY = "ADANI PORTS AND SPECIAL ECONOMIC ZONE LIMITED"
EXPECTED_ISIN = "INE742F01042"
EXPECTED_ENTITY_ID = "532921"
EXPECTED_ENTITY_SCHEME = "http://www.sebi.gov.in/in-capmkt/ScripCode"
EXPECTED_PERIOD_END_API = "30-Sep-2026"
EXPECTED_DURATION = {"startdate": "2026-07-01", "enddate": "2026-09-30"}
EXPECTED_INSTANT = {"instant": "2026-09-30"}
EXPECTED_SCHEMA = "in-capmkt-ent-2026-01-31.xsd"
MAX_INSTANCE_BYTES = 12 * 1024 * 1024
INR_CRORE = Decimal("10000000")
HALF_CRORE_TOLERANCE = Decimal("5000000")

HEADERS = {
    "User-Agent": "IndianStockIntelligence/1.0 (+read-only NSE XBRL provider reconciliation)",
    "Accept": "application/json,text/html,application/xml,text/xml,*/*",
    "Referer": LISTING_PAGE_URL,
    "Origin": "https://www.nseindia.in",
}

# Sanitized, actual latest-quarter values from the saved provider pilot reports
# (GitHub Actions runs 52447492983 and 52447568966, symbol ADANIPORTS,
# consolidated, period ended 2026-09-30). These are not current provider calls.
DALALOS_SAMPLE = {
    "currency": "INR",
    "stale": False,
    "period_end": "2026-09-30",
    "income": {
        "revenue_from_operations": Decimal("113404000000"),
        "interest_expense": Decimal("10060500000"),
        "depreciation": Decimal("17129600000"),
        "pretax_income": Decimal("43262500000"),
        "share_of_associates": Decimal("1395100000"),
        "pretax_income_after_associates": Decimal("44657600000"),
        "net_income": Decimal("36824400000"),
    },
    "balance_sheet": {
        "total_assets": Decimal("1969205200000"),
        "total_debt": Decimal("577165100000"),
        "total_liabilities": Decimal("915988700000"),
        "cash": Decimal("50744500000"),
    },
}

# Fincrux did not declare currency or scale. INR crore is inferred only for the
# quarterly_results section from the four-metric/four-period corroboration
# already implemented in fundamentals-api-test.py. The balance_sheet section
# is intentionally NOT assigned that inferred scale.
FINCRUX_SAMPLE = {
    "period_end": "2026-09-30",
    "quarterly_results": {
        "sales": Decimal("11340"),
        "interest": Decimal("1006"),
        "depreciation": Decimal("1713"),
        "profit_before_tax": Decimal("4466"),
        "net_profit": Decimal("3682"),
        "expenses": Decimal("4534"),
    },
    "balance_sheet": {
        "total_assets": Decimal("196921"),
        "borrowings": Decimal("65998"),
    },
    "quarterly_scale": {
        "status": "INFERRED_BY_CROSS_PROVIDER",
        "currency": "INR",
        "scale_label": "INR_CRORE_INFERRED",
        "to_inr_multiplier": INR_CRORE,
        "evidence_source": "four quarterly metrics across four common periods",
        "evidence_count": 16,
        "matched_metric_count": 4,
        "matched_period_count": 4,
        "max_relative_difference": Decimal("0.000286"),
    },
    "balance_sheet_scale": {"status": "UNKNOWN_OR_UNSUPPORTED"},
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

def _normalise_company(value) -> str:
    return " ".join(str(value or "").strip().casefold().split())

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
        "status": "not_started",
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
    meta["xbrl_field_value"] = str(row.get("xbrl") or "")
    if _normalise_company(row.get("cmName")) != _normalise_company(EXPECTED_COMPANY):
        return "", {**meta, "status": "company_name_mismatch"}
    url = _trusted_xbrl_url(row.get("xbrl"))
    if not url:
        return "", {**meta, "status": "untrusted_or_missing_xbrl_url"}
    return url, {**meta, "status": "passed"}

def _period_matches(fact: dict, expected: dict) -> bool:
    actual = fact.get("period") or {}
    return all(actual.get(key) == value for key, value in expected.items())

def _find_fact(result: dict, concepts: tuple[str, ...], period: dict) -> dict | None:
    """Find one unique non-dimensional INR fact; return its concept and value."""
    for concept in concepts:
        matches = [
            fact for fact in result.get("facts", [])
            if str(fact.get("concept") or "").casefold() == concept.casefold()
            and _period_matches(fact, period)
            and not fact.get("is_dimensioned")
            and fact.get("unit_is_divide") is False
            and "iso4217:INR" in (fact.get("unit") or [])
            and fact.get("normalized_value") not in (None, "")
        ]
        if len(matches) == 1:
            try:
                value = Decimal(str(matches[0]["normalized_value"]))
            except Exception:
                continue
            if value.is_finite():
                return {
                    "concept": matches[0].get("concept"),
                    "value_inr": value,
                    "decimals": matches[0].get("decimals"),
                }
    return None

def _compare(label: str, provider_value: Decimal | None, xbrl_value: Decimal | None,
             *, tolerance: Decimal = HALF_CRORE_TOLERANCE, definition_status="MAPPED") -> dict:
    if provider_value is None or xbrl_value is None:
        return {
            "metric": label, "status": "MISSING_OR_AMBIGUOUS_FACT",
            "provider_value_inr": str(provider_value) if provider_value is not None else None,
            "xbrl_value_inr": str(xbrl_value) if xbrl_value is not None else None,
            "definition_status": definition_status,
        }
    difference = abs(provider_value - xbrl_value)
    relative = difference / abs(xbrl_value) if xbrl_value else None
    within = difference <= tolerance
    return {
        "metric": label,
        "status": "NUMERIC_MATCH_WITHIN_ROUNDING" if within else "DISAGREEMENT_REVIEW",
        "definition_status": definition_status,
        "provider_value_inr": str(provider_value),
        "xbrl_value_inr": str(xbrl_value),
        "absolute_difference_inr": str(difference),
        "relative_difference": str(relative) if relative is not None else None,
        "tolerance_inr": str(tolerance),
    }

def reconcile_provider_sample(result: dict) -> dict:
    facts = {}
    income_concepts = {
        "revenue_from_operations": ("revenuefromoperations", "revenue"),
        "interest_expense": ("financecosts", "interestexpense", "financecost"),
        "depreciation": (
            "depreciationdepletionandamortisationexpense",
            "depreciationdepletionamortisationexpense",
            "depreciationexpense",
        ),
        "profit_before_tax": ("profitbeforetax",),
        "share_of_associates": (
            "shareofprofitlossofassociatesandjointventuresaccountedforusingequitymethod",
            "shareofprofitlossfromassociates",
        ),
        "net_income": ("profitlossforperiod", "profitloss"),
    }
    for label, concepts in income_concepts.items():
        facts[label] = _find_fact(result, concepts, EXPECTED_DURATION)

    pbt_after_associates = None
    if facts["profit_before_tax"] and facts["share_of_associates"]:
        pbt_after_associates = (
            facts["profit_before_tax"]["value_inr"]
            + facts["share_of_associates"]["value_inr"]
        )

    dalal = DALALOS_SAMPLE
    fincrux = FINCRUX_SAMPLE
    comparisons = [
        _compare(
            "DalalOS revenue from operations",
            dalal["income"]["revenue_from_operations"],
            facts["revenue_from_operations"]["value_inr"] if facts["revenue_from_operations"] else None,
        ),
        _compare(
            "Fincrux sales (quarterly inferred INR crore)",
            fincrux["quarterly_results"]["sales"] * fincrux["quarterly_scale"]["to_inr_multiplier"],
            facts["revenue_from_operations"]["value_inr"] if facts["revenue_from_operations"] else None,
        ),
        _compare(
            "DalalOS interest expense",
            dalal["income"]["interest_expense"],
            facts["interest_expense"]["value_inr"] if facts["interest_expense"] else None,
        ),
        _compare(
            "Fincrux interest (quarterly inferred INR crore)",
            fincrux["quarterly_results"]["interest"] * fincrux["quarterly_scale"]["to_inr_multiplier"],
            facts["interest_expense"]["value_inr"] if facts["interest_expense"] else None,
        ),
        _compare(
            "DalalOS depreciation",
            dalal["income"]["depreciation"],
            facts["depreciation"]["value_inr"] if facts["depreciation"] else None,
        ),
        _compare(
            "Fincrux depreciation (quarterly inferred INR crore)",
            fincrux["quarterly_results"]["depreciation"] * fincrux["quarterly_scale"]["to_inr_multiplier"],
            facts["depreciation"]["value_inr"] if facts["depreciation"] else None,
        ),
        _compare(
            "DalalOS PBT after share of associates",
            dalal["income"]["pretax_income_after_associates"],
            pbt_after_associates,
        ),
        _compare(
            "Fincrux PBT (quarterly inferred INR crore)",
            fincrux["quarterly_results"]["profit_before_tax"] * fincrux["quarterly_scale"]["to_inr_multiplier"],
            pbt_after_associates,
        ),
        _compare(
            "DalalOS net income (definition review)",
            dalal["income"]["net_income"],
            facts["net_income"]["value_inr"] if facts["net_income"] else None,
            definition_status="REVIEW_GROUP_NET_INCOME_VS_OWNERS_ONLY",
        ),
        _compare(
            "Fincrux net profit (definition review; quarterly inferred INR crore)",
            fincrux["quarterly_results"]["net_profit"] * fincrux["quarterly_scale"]["to_inr_multiplier"],
            facts["net_income"]["value_inr"] if facts["net_income"] else None,
            definition_status="REVIEW_GROUP_NET_PROFIT_ATTRIBUTION",
        ),
    ]

    balance_sheet = {
        "total_assets": _find_fact(result, ("assets", "totalassets"), EXPECTED_INSTANT),
        "total_liabilities": _find_fact(result, ("liabilities", "totalliabilities"), EXPECTED_INSTANT),
        "cash": _find_fact(
            result,
            ("cashequivalentsandbankbalances", "cashandcashequivalents", "cashandcash_equivalents"),
            EXPECTED_INSTANT,
        ),
        "current_borrowings": _find_fact(
            result,
            ("borrowingscurrent", "currentborrowings", "shorttermborrowings"),
            EXPECTED_INSTANT,
        ),
        "noncurrent_borrowings": _find_fact(
            result,
            ("borrowingsnoncurrent", "noncurrentborrowings", "longtermborrowings"),
            EXPECTED_INSTANT,
        ),
    }
    total_debt = None
    if balance_sheet["current_borrowings"] and balance_sheet["noncurrent_borrowings"]:
        total_debt = (
            balance_sheet["current_borrowings"]["value_inr"]
            + balance_sheet["noncurrent_borrowings"]["value_inr"]
        )
    comparisons.extend([
        _compare(
            "DalalOS total assets",
            dalal["balance_sheet"]["total_assets"],
            balance_sheet["total_assets"]["value_inr"] if balance_sheet["total_assets"] else None,
        ),
        _compare(
            "DalalOS total liabilities",
            dalal["balance_sheet"]["total_liabilities"],
            balance_sheet["total_liabilities"]["value_inr"] if balance_sheet["total_liabilities"] else None,
            definition_status="MAPPED_LIABILITIES_EXCLUDING_EQUITY",
        ),
        _compare(
            "DalalOS cash",
            dalal["balance_sheet"]["cash"],
            balance_sheet["cash"]["value_inr"] if balance_sheet["cash"] else None,
        ),
        _compare(
            "DalalOS total debt (current + non-current borrowings)",
            dalal["balance_sheet"]["total_debt"],
            total_debt,
            definition_status="MAPPED_CURRENT_PLUS_NONCURRENT_BORROWINGS",
        ),
    ])

    # Fincrux quarterly scale inference is not reused for balance_sheet.
    comparisons.extend([
        {
            "metric": "Fincrux balance-sheet total assets",
            "status": "NOT_COMPARABLE_SECTION_SCALE_UNVERIFIED",
            "provider_value": str(fincrux["balance_sheet"]["total_assets"]),
            "provider_unit_status": fincrux["balance_sheet_scale"]["status"],
            "reason": "Quarterly-results scale inference cannot be transferred to the balance_sheet section.",
        },
        {
            "metric": "Fincrux balance-sheet borrowings",
            "status": "NOT_COMPARABLE_SECTION_SCALE_UNVERIFIED",
            "provider_value": str(fincrux["balance_sheet"]["borrowings"]),
            "provider_unit_status": fincrux["balance_sheet_scale"]["status"],
            "reason": "Currency/scale and definition are not established for the Fincrux balance-sheet section.",
        },
        {
            "metric": "Fincrux quarterly expenses",
            "status": "NOT_COMPARABLE_DEFINITION",
            "provider_value": str(fincrux["quarterly_results"]["expenses"]),
            "reason": "Simplified Fincrux Expenses is not mapped to DalalOS or the corresponding XBRL expense total.",
        },
        {
            "metric": "Quarterly cash flow",
            "status": "NOT_COMPARABLE_CADENCE",
            "reason": "DalalOS quarterly response has no quarterly cash flow; Fincrux cash-flow section is annual in this sample.",
        },
    ])

    numeric_rows = [row for row in comparisons if row["status"] in {
        "NUMERIC_MATCH_WITHIN_ROUNDING", "DISAGREEMENT_REVIEW",
    }]
    matches = sum(row["status"] == "NUMERIC_MATCH_WITHIN_ROUNDING" for row in numeric_rows)
    disagreements = sum(row["status"] == "DISAGREEMENT_REVIEW" for row in numeric_rows)
    required_labels = {
        "DalalOS revenue from operations",
        "Fincrux sales (quarterly inferred INR crore)",
        "DalalOS interest expense",
        "Fincrux interest (quarterly inferred INR crore)",
        "DalalOS depreciation",
        "Fincrux depreciation (quarterly inferred INR crore)",
        "DalalOS PBT after share of associates",
        "Fincrux PBT (quarterly inferred INR crore)",
        "DalalOS total assets",
        "DalalOS total liabilities",
        "DalalOS cash",
        "DalalOS total debt (current + non-current borrowings)",
    }
    required_results = {
        row["metric"]: row["status"]
        for row in comparisons
        if row.get("metric") in required_labels
    }
    required_missing = sorted(required_labels - set(required_results))
    required_not_matched = sorted(
        label for label, status in required_results.items()
        if status != "NUMERIC_MATCH_WITHIN_ROUNDING"
    )
    required_checks_pass = not required_missing and not required_not_matched
    return {
        "status": "passed" if required_checks_pass and disagreements == 0 else "review_required",
        "required_comparison_count": len(required_labels),
        "required_checks_pass": required_checks_pass,
        "required_missing": required_missing,
        "required_not_matched": required_not_matched,
        "issuer": EXPECTED_SYMBOL,
        "statement_basis": "consolidated",
        "duration_period": EXPECTED_DURATION,
        "balance_sheet_as_of": "2026-09-30",
        "xbrl_selected_facts": {
            key: {
                "concept": value["concept"],
                "value_inr": str(value["value_inr"]),
                "decimals": value["decimals"],
            } if value else None
            for key, value in facts.items()
        } | {
            "profit_before_tax_after_associates": (
                str(pbt_after_associates) if pbt_after_associates is not None else None
            ),
            "total_debt_current_plus_noncurrent": str(total_debt) if total_debt is not None else None,
        },
        "balance_sheet_selected_facts": {
            key: {
                "concept": value["concept"],
                "value_inr": str(value["value_inr"]),
                "decimals": value["decimals"],
            } if value else None
            for key, value in balance_sheet.items()
        },
        "comparison_count": len(numeric_rows),
        "match_count": matches,
        "disagreement_count": disagreements,
        "comparisons": comparisons,
        "provider_unit_provenance": {
            "dalalos": "Provider-declared INR; source sample explicitly reported stale=false.",
            "fincrux_quarterly_results": {
                "status": "INFERRED_BY_CROSS_PROVIDER",
                "scale_label": "INR_CRORE_INFERRED",
                "multiplier": str(INR_CRORE),
                "evidence": {
                    "matched_value_count": 16,
                    "matched_metric_count": 4,
                    "matched_period_count": 4,
                    "max_relative_difference": str(fincrux["quarterly_scale"]["max_relative_difference"]),
                },
            },
            "fincrux_balance_sheet": "UNKNOWN_OR_UNSUPPORTED; no quarterly scale carry-over.",
        },
        "source_limitations": [
            "Cash-flow comparison is withheld because provider periods/cadence do not align.",
            "Fincrux balance-sheet units and metric definition remain unverified.",
            "Fincrux net profit and DalalOS net income are shown as definition-review items.",
        ],
    }

def run_probe(session=None) -> dict:
    report = {
        "mode": "read_only_nse_adaniports_provider_sample_reconciliation",
        "listing_api_url": LISTING_API_URL,
        "expected_symbol": EXPECTED_SYMBOL,
        "expected_entity_id": EXPECTED_ENTITY_ID,
        "expected_isin": EXPECTED_ISIN,
        "expected_entity_scheme": EXPECTED_ENTITY_SCHEME,
        "expected_duration": EXPECTED_DURATION,
        "expected_balance_sheet_as_of": "2026-09-30",
        "provider_api_calls": 0,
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
        report["blocker"] = "No unique verified consolidated NSE filing was returned; no URL was guessed."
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
    report["context_count"] = len(facts.get("contexts", {}))
    report["numeric_fact_count"] = len(facts.get("facts", []))
    report["text_metadata_count"] = len(facts.get("text_facts", []))
    report["schema_refs"] = facts.get("schema_refs", [])
    report["period_classes"] = sorted({
        context.get("period_class", "")
        for context in facts.get("contexts", {}).values()
    })
    # Include only selected instant-fact names/values for balance-sheet taxonomy
    # inspection; no raw provider payload, credentials or full XML is emitted.
    report["instant_fact_concept_catalog"] = [
        {
            "concept": fact.get("concept"),
            "normalized_value": fact.get("normalized_value"),
            "unit": fact.get("unit"),
            "is_dimensioned": fact.get("is_dimensioned"),
            "dimensions": fact.get("dimensions", []),
        }
        for fact in facts.get("facts", [])
        if (fact.get("period") or {}).get("instant") == "2026-09-30"
        and any(
            token in str(fact.get("concept") or "").casefold()
            for token in ("asset", "liabilit", "cash", "borrow", "equity")
        )
    ][:80]

    valid, reason = validate_xbrl_result(
        facts,
        {EXPECTED_ENTITY_ID},
        expected_entity_schemes={EXPECTED_ENTITY_SCHEME},
        expected_metadata={
            "symbol": EXPECTED_SYMBOL,
            "isin": EXPECTED_ISIN,
            "nameofthecompany": EXPECTED_COMPANY,
            "natureofreportstandaloneconsolidated": "Consolidated",
        },
        expected_period=EXPECTED_DURATION,
        expected_schema_refs={EXPECTED_SCHEMA},
    )
    report["issuer_and_period_status"] = "passed" if valid else "failed"
    report["issuer_and_period_message"] = reason
    if valid:
        reconciliation = reconcile_provider_sample(facts)
        report["reconciliation"] = reconciliation
        report["reconciliation_status"] = reconciliation["status"]
    return report

if __name__ == "__main__":
    result = run_probe()
    output = Path("adaniports-xbrl-provider-reconciliation.json")
    output.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(json.dumps(result, indent=2, default=str))
    for key in ("metadata_status", "transport_status", "parser_status",
                "issuer_and_period_status", "reconciliation_status"):
        print(f"ADANIPORTS_{key.upper()}={result[key].upper()}")
    if result["transport_status"] == "passed" and (
        result["parser_status"] != "passed"
        or result["issuer_and_period_status"] != "passed"
        or result["reconciliation_status"] != "passed"
    ):
        raise SystemExit(1)
