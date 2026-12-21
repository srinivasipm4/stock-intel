"""Read-only five-company DalalOS and Fincrux fundamentals coverage pilot."""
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
FINCRUX_KEY = os.environ.get("FINCRUX_API_KEY", "").strip()


def summarize(provider, symbol, company, response):
    print(f"\\n--- {provider} | {company} ({symbol}) ---", flush=True)
    print("HTTP:", response.status_code, flush=True)
    try:
        payload = response.json()
    except ValueError:
        print("Non-JSON response:", response.text[:500], flush=True)
        return False

    if not isinstance(payload, dict):
        print("Unexpected payload type:", type(payload).__name__, flush=True)
        return response.ok

    print("API status:", payload.get("status", payload.get("success", "not supplied")), flush=True)
    data = payload.get("data", payload)
    if isinstance(data, dict):
        for key in ("company", "company_name", "trading_symbol", "nse_symbol",
                    "statement_type", "period_type", "last_updated_at",
                    "last_updated", "as_of", "source", "source_document_url",
                    "document_check", "data_basis", "basis_fallback"):
            if key in data:
                value = data[key]
                print(f"{key}: {json.dumps(value, ensure_ascii=False, default=str)[:500]}", flush=True)
        print("Data sections:", ", ".join(data.keys()), flush=True)
        for key, value in data.items():
            if isinstance(value, list):
                print(f"{key}: {len(value)} rows", flush=True)
                for row in value[:2]:
                    print(f"  sample: {json.dumps(row, ensure_ascii=False, default=str)[:900]}", flush=True)
            elif isinstance(value, dict):
                print(f"{key}: object with keys {list(value.keys())[:18]}", flush=True)
                if key in ("income", "balance_sheet", "cash_flow", "cash_flows"):
                    print(f"  sample: {json.dumps(value, ensure_ascii=False, default=str)[:900]}", flush=True)
    else:
        print("Data type:", type(data).__name__, flush=True)
        print("Data sample:", json.dumps(data, ensure_ascii=False, default=str)[:900], flush=True)

    api_ok = payload.get("status", "success") == "success"
    success_ok = payload.get("success", True) in (True, "true", "success")
    return response.ok and api_ok and success_ok


def request_one(provider, symbol, company):
    if provider == "DalalOS":
        if not DALAL_KEY:
            print(f"DalalOS | {symbol}: DALAL_API_KEY secret missing.", flush=True)
            return False
        url = f"https://mcp.dalalos.in/v1/stocks/{symbol}/financials"
        headers = {"Authorization": f"Bearer {DALAL_KEY}", "Accept": "application/json"}
        params = {"period_type": "quarterly", "limit": 4, "statement_type": "consolidated"}
    else:
        if not FINCRUX_KEY:
            print(f"Fincrux | {symbol}: FINCRUX_API_KEY secret missing.", flush=True)
            return False
        url = f"https://api.fincrux.org/api/financials/{symbol}"
        headers = {"Accept": "application/json"}
        params = {"api_key": FINCRUX_KEY, "statement_type": "consolidated"}

    try:
        response = requests.get(url, headers=headers, params=params, timeout=TIMEOUT)
        return summarize(provider, symbol, company, response)
    except requests.RequestException as exc:
        print(f"{provider} | {symbol} request failed: {type(exc).__name__}: {str(exc)[:250]}", flush=True)
        return False


print("FIVE-COMPANY FUNDAMENTALS PILOT - READ ONLY", flush=True)
print("Consolidated quarterly data requested from both providers.", flush=True)
print("No Google Sheets, Telegram, or production monitor operations are performed.", flush=True)
results = {}
for symbol, company in COMPANIES:
    results[(symbol, "DalalOS")] = request_one("DalalOS", symbol, company)
    results[(symbol, "Fincrux")] = request_one("Fincrux", symbol, company)

print("\\n===== COVERAGE SUMMARY =====", flush=True)
for (symbol, provider), ok in results.items():
    print(f"{symbol} | {provider}: {'HTTP/API PASS' if ok else 'CHECK'}", flush=True)
print("PASS means the endpoint returned a successful API response; it does not certify financial accuracy.", flush=True)
if not any(results.values()):
    sys.exit(1)
