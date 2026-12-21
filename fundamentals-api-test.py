"""DalalOS five-company financial-field and data-quality validation.

Read-only diagnostic: no Google Sheets, Telegram, or production monitor writes.
"""
import json
import os
import sys
import requests

COMPANIES = [
    ("HDFCBANK", "HDFC Bank"),
    ("BAJFINANCE", "Bajaj Finance"),
    ("ACCELYA", "Accelya Solutions India"),
    ("APLLTD", "Alembic Pharmaceuticals"),
    ("ADANIPORTS", "Adani Ports"),
]
TIMEOUT = 30
DALAL_KEY = os.environ.get("DALAL_API_KEY", "").strip()

# These are reported as filed values. INR amounts are additionally shown in crore.
AMOUNT_FIELDS = {
    "revenue", "revenue_from_operations", "total_revenue", "total_income",
    "interest_income", "interest_expense", "net_interest_income",
    "other_income", "operating_income", "ebitda", "ebitda_ex_other_income",
    "ebitda_before_exceptional", "ebit_ex_other_income", "depreciation",
    "total_expenses", "pretax_income", "pretax_income_after_associates",
    "tax", "income_tax", "net_income", "net_income_continuing",
    "net_income_owners", "net_income_nci", "total_assets", "total_liabilities",
    "stockholders_equity", "total_debt", "cash_and_equivalents",
    "operating_cash_flow", "investing_cash_flow", "financing_cash_flow",
    "free_cash_flow",
}
RATIO_FIELDS = {
    "roe", "roa", "roce", "net_margin", "operating_margin",
    "gross_margin", "current_ratio", "debt_to_equity",
    "interest_coverage", "eps", "diluted_eps",
}


def fmt_value(key, value):
    if value is None:
        return "null"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if key in AMOUNT_FIELDS:
            return f"{value:,.2f} INR (₹{value / 10000000:,.2f} cr)"
        return f"{value:,.4f}"
    return str(value)


def print_section(label, obj, wanted):
    if not isinstance(obj, dict):
        return
    found = [(k, v) for k, v in obj.items()
             if k in wanted or k.endswith("_status") or k.endswith("_basis")
             or k.endswith("_check") or k.endswith("_reason")]
    if found:
        print(f"  {label}:")
        for key, value in found:
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False, default=str)
            print(f"    {key}: {fmt_value(key, value)}")


def inspect_period(period):
    print(
        f"  PERIOD {period.get('fiscal_label')} | end={period.get('period_end')} "
        f"| basis={period.get('statement_type')} | fallback={period.get('basis_fallback')} "
        f"| source={period.get('source')} | filed_at={period.get('filed_at')}",
        flush=True,
    )
    print(f"    data_basis={period.get('data_basis')}", flush=True)
    print(f"    source_document_url={period.get('source_document_url')}", flush=True)
    print(f"    document_check={json.dumps(period.get('document_check'), ensure_ascii=False)}", flush=True)

    income = period.get("income", {})
    print_section("income", income, AMOUNT_FIELDS | RATIO_FIELDS)
    print_section("balance_sheet", period.get("balance_sheet", {}),
                   AMOUNT_FIELDS | RATIO_FIELDS)
    print_section("cash_flow", period.get("cash_flow", period.get("cash_flows", {})),
                   AMOUNT_FIELDS)
    print_section("ratios", period.get("ratios", {}), RATIO_FIELDS)

    # Report reconciliation and provenance flags even when no value is present.
    for section_name in ("income", "balance_sheet", "cash_flow", "ratios"):
        section = period.get(section_name, {})
        if isinstance(section, dict):
            flags = {k: v for k, v in section.items()
                     if any(token in k for token in (
                         "status", "basis", "check", "caution", "reason", "gap"
                     ))}
            if flags:
                print(f"    {section_name}_quality_flags={json.dumps(flags, ensure_ascii=False, default=str)}")



# Company/metric mapping cautions identified during the pilot.
# These flags prevent ambiguous values from being treated as clean inputs.
MANUAL_REVIEW_FIELDS = {
    "HDFCBANK": {
        "total_revenue": "Bank field represents total income; do not compare with non-bank revenue.",
        "pretax_income": "Document/XBRL reconciliation conflict in the pilot.",
        "net_income": "Document/XBRL reconciliation conflict in the pilot.",
        "total_liabilities": "Field was absent in the pilot response.",
    },
    "BAJFINANCE": {
        "pretax_income": "Document/XBRL reconciliation difference in the pilot.",
    },
    "APLLTD": {
        "net_income": "Confirm whether this is profit before or after non-controlling interest.",
    },
    "ADANIPORTS": {
        "pretax_income": "Confirm treatment of associates/JVs and exceptional items before comparison.",
    },
}


def period_quality(period):
    check = period.get("document_check")
    status = check.get("status") if isinstance(check, dict) else None
    if status == "confirmed":
        return "ACCEPTED", "DalalOS document check confirmed at period level; not an independent audit."
    if status == "conflict":
        return "REVIEW", "DalalOS reports one or more document/XBRL reconciliation conflicts."
    return "UNVERIFIED", "No confirmed document check is available."


def metric_quality(symbol, period, section_name, field):
    check = period.get("document_check")
    check = check if isinstance(check, dict) else {}
    doc_status = check.get("status")
    conflicts = check.get("conflicts") or []
    conflict_fields = {
        item.get("field") for item in conflicts if isinstance(item, dict)
    }
    failed_checks = check.get("xbrl_checks_failed") or []

    manual_reason = MANUAL_REVIEW_FIELDS.get(symbol, {}).get(field)
    if manual_reason:
        return "REVIEW", manual_reason

    if field in conflict_fields:
        return "REVIEW", "This metric is explicitly listed in DalalOS document/XBRL conflicts."

    income = period.get("income") if isinstance(period.get("income"), dict) else {}
    attribution = income.get("attribution_status")
    if field in ("net_income", "net_income_owners", "net_income_nci"):
        if attribution and attribution not in ("reconciled", "verified"):
            return "REVIEW", f"Profit attribution status is {attribution}; confirm owners/NCI treatment."

    if field == "pretax_income" and income.get("pretax_basis") == "before_associates":
        return "REVIEW", "PBT is before associates/JVs; compare with the after-associates measure when appropriate."

    if doc_status == "conflict":
        if failed_checks:
            return "UNVERIFIED", "Period-level reconciliation failed; this field is not named in the explicit conflict list."
        return "UNVERIFIED", "Period document check is conflicted; this field was not individually confirmed."

    if doc_status == "confirmed":
        return "ACCEPTED", "Period document check confirmed; field definition and accounting basis must still be respected."

    return "UNVERIFIED", "No confirmed document check is available for this period."


def print_quality_summary(symbol, period):
    overall, overall_reason = period_quality(period)
    print(f"  QUALITY SUMMARY: period={overall} | reason={overall_reason}", flush=True)
    income = period.get("income") if isinstance(period.get("income"), dict) else {}
    balance = period.get("balance_sheet") if isinstance(period.get("balance_sheet"), dict) else {}
    cash = period.get("cash_flow", period.get("cash_flows", {}))
    cash = cash if isinstance(cash, dict) else {}
    ratios = period.get("ratios") if isinstance(period.get("ratios"), dict) else {}

    for section_name, section in (
        ("income", income), ("balance_sheet", balance),
        ("cash_flow", cash), ("ratios", ratios)
    ):
        for field, value in section.items():
            if value is None or (field not in AMOUNT_FIELDS and field not in RATIO_FIELDS):
                continue
            field_status, reason = metric_quality(symbol, period, section_name, field)
            print(
                f"    METRIC {section_name}.{field}: {field_status} | "
                f"{fmt_value(field, value)} | {reason}",
                flush=True,
            )

    print("  QUALITY RULE: period status is not copied blindly to every metric. "
          "Explicit conflicts and accounting-definition cautions take priority. "
          "UNVERIFIED does not mean incorrect.", flush=True)

def request_company(symbol, company):
    print(f"\n===== {company} ({symbol}) =====", flush=True)
    if not DALAL_KEY:
        print("DALAL_API_KEY secret missing.", flush=True)
        return False
    url = f"https://mcp.dalalos.in/v1/stocks/{symbol}/financials"
    headers = {"Authorization": f"Bearer {DALAL_KEY}", "Accept": "application/json"}
    params = {
        "period_type": "quarterly",
        "limit": 4,
        "statement_type": "consolidated",
    }
    try:
        response = requests.get(url, headers=headers, params=params, timeout=TIMEOUT)
    except requests.RequestException as exc:
        print(f"Request failed: {type(exc).__name__}: {str(exc)[:250]}", flush=True)
        return False

    print(f"HTTP: {response.status_code}", flush=True)
    try:
        payload = response.json()
    except ValueError:
        print(f"Non-JSON response: {response.text[:500]}", flush=True)
        return False

    if not response.ok or payload.get("status") != "success":
        print(json.dumps(payload, ensure_ascii=False, default=str)[:1200], flush=True)
        return False

    data = payload.get("data") or {}
    print(
        f"Company={data.get('name')} | symbol={data.get('nse_symbol')} "
        f"| requested_basis=consolidated | served_basis={data.get('statement_type')} "
        f"| currency={data.get('currency')} | period_type={data.get('period_type')}",
        flush=True,
    )
    print(f"statement_scope={json.dumps(data.get('statement_scope'), ensure_ascii=False)}", flush=True)
    print(f"response_stale={payload.get('stale')} | cached_at={payload.get('cached_at')} "
          f"| data_age_seconds={payload.get('data_age_seconds')}", flush=True)

    periods = data.get("periods") or []
    print(f"Returned periods: {len(periods)}", flush=True)
    for period in periods:
        inspect_period(period)
        print_quality_summary(symbol, period)

    print("Company-level bank ratios:", json.dumps(data.get("bank_ratios"), ensure_ascii=False, default=str), flush=True)
    print("Company-level definitions:", json.dumps(data.get("definitions"), ensure_ascii=False, default=str)[:3500], flush=True)
    return bool(periods)


print("DALALOS FINANCIAL FIELD VALIDATION - READ ONLY", flush=True)
print("Five pilot companies; consolidated quarterly statements; up to four periods each.", flush=True)
print("Amounts are shown both as returned in INR and converted to crore for readability.", flush=True)
print("No Fincrux calls, Google Sheets writes, Telegram messages, or production monitor changes.", flush=True)

results = {}
for symbol, company in COMPANIES:
    results[symbol] = request_company(symbol, company)

print("\n===== COVERAGE SUMMARY =====", flush=True)
for symbol, ok in results.items():
    print(f"{symbol}: {'DATA RETURNED' if ok else 'CHECK REQUIRED'}", flush=True)
print("DATA RETURNED confirms availability only; it does not certify accuracy.", flush=True)
if not any(results.values()):
    sys.exit(1)
