"""Archived DalalOS ten-company financial-field/data-quality pilot.

Read-only historical diagnostic; not part of production monitoring or CI.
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
    ("TCS", "Tata Consultancy Services"),
    ("LARSEN", "Larsen & Toubro"),
    ("MARUTI", "Maruti Suzuki India"),
    ("NTPC", "NTPC"),
    ("SBILIFE", "SBI Life Insurance"),
]
TIMEOUT = 30
DALAL_KEY = os.environ.get("DALAL_API_KEY", "").strip()
AMOUNT_FIELDS = {
    "revenue", "revenue_from_operations", "total_revenue", "total_income",
    "interest_income", "interest_expense", "net_interest_income", "other_income",
    "operating_income", "ebitda", "ebitda_ex_other_income", "ebitda_before_exceptional",
    "ebit_ex_other_income", "depreciation", "total_expenses", "pretax_income",
    "pretax_income_after_associates", "tax", "income_tax", "net_income",
    "net_income_continuing", "net_income_owners", "net_income_nci", "total_assets",
    "total_liabilities", "stockholders_equity", "total_debt", "cash_and_equivalents",
    "operating_cash_flow", "investing_cash_flow", "financing_cash_flow", "free_cash_flow",
}
RATIO_FIELDS = {
    "roe", "roa", "roce", "net_margin", "operating_margin", "gross_margin",
    "current_ratio", "debt_to_equity", "interest_coverage", "eps", "diluted_eps",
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
    print(f"  PERIOD {period.get('fiscal_label')} | end={period.get('period_end')} | basis={period.get('statement_type')} | fallback={period.get('basis_fallback')} | source={period.get('source')} | filed_at={period.get('filed_at')}", flush=True)
    print(f"    data_basis={period.get('data_basis)}", flush=True)
    print(f"    source_document_url={period.get('source_document_url')}", flush=True)
    print(f"    document_check={json.dumps(period.get('document_check'), ensure_ascii=False)}", flush=True)
    for section_name in ("income", "balance_sheet", "cash_flow", "ratios"):
        section = period.get(section_name, period.get("cash_flows", {}) if section_name == "cash_flow" else {})
        print_section(section_name, section, AMOUNT_FIELDS | RATIO_FIELDS)


def request_company(symbol, company):
    print(f"\n===== {company} ({symbol}) =====", flush=True)
    if not DALAL_KEY:
        print("DALAL_API_KEY secret missing.", flush=True)
        return False
    url = f"https://mcp.dalalos.in/v1/stocks/{symbol}/financials"
    headers = {"Authorization": f"Bearer {DALAL_KEY}", "Accept": "application/json"}
    params = {"period_type": "quarterly", "limit": 4, "statement_type": "consolidated"}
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
    print(f"Company={data.get('name')} | symbol={data.get('nse_symbol')} | requested_basis=consolidated | served_basis={data.get('statement_type')} | currency={data.get('currency')} | period_type={data.get('period_type')}", flush=True)
    print(f"statement_scope={json.dumps(data.get('statement_scope'), ensure_ascii=False)}", flush=True)
    print(f"response_stale={payload.get('stale')} | cached_at={payload.get('cached_at')} | data_age_seconds={payload.get('data_age_seconds')}", flush=True)
    periods = data.get("periods") or []
    print(f"Returned periods: {len(periods)}", flush=True)
    for period in periods:
        inspect_period(period)
    print("Company-level bank ratios:", json.dumps(data.get("bank_ratios"), ensure_ascii=False, default=str), flush=True)
    print("Company-level definitions:", json.dumps(data.get("definitions"), ensure_ascii=False, default=str)[:3500], flush=True)
    return bool(periods)


print("DALALOS FINANCIAL FIELD VALIDATION - READ ONLY", flush=True)
print("Ten cross-sector pilot companies; consolidated quarterly statements; up to four periods each.", flush=True)
print("No Google Sheets writes, Telegram messages, or production monitor changes.", flush=True)
results = {symbol: request_company(symbol, company) for symbol, company in COMPANIES}
print("\n===== COVERAGE SUMMARY =====", flush=True)
for symbol, ok in results.items():
    print(f"{symbol}: {'DATA RETURNED' if ok else 'CHECK REQUIRED'}", flush=True)
print("DATA RETURNED confirms availability only; it does not certify accuracy.", flush=True)
if not any(results.values()):
    sys.exit(1)
