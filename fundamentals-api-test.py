"""Read-only DalalOS and Fincrux fundamentals pilot for Adani Ports."""
import json
import os
import sys
import requests

SYMBOL = "ADANIPORTS"
TIMEOUT = 30
dalal_key = os.environ.get("DALAL_API_KEY", "").strip()
fincrux_key = os.environ.get("FINCRUX_API_KEY", "").strip()

def summarize(label, response):
    print(f"\n===== {label} =====", flush=True)
    print("HTTP:", response.status_code, flush=True)
    try:
        payload = response.json()
    except ValueError:
        print("Non-JSON response:", response.text[:1200], flush=True)
        return False
    # Never print request URLs, headers, or credentials.
    if isinstance(payload, dict):
        print("Top-level keys:", list(payload.keys()), flush=True)
        print("API status:", payload.get("status", payload.get("success", "not supplied")), flush=True)
        data = payload.get("data", payload)
        if isinstance(data, dict):
            print("Data keys:", list(data.keys()), flush=True)
            for key in (
                "company", "company_name", "trading_symbol", "nse_symbol",
                "statement_type", "period_type", "last_updated_at",
                "last_updated", "as_of", "source"
            ):
                if key in data:
                    print(f"{key}: {data[key]}", flush=True)
            for key, value in data.items():
                if isinstance(value, list):
                    print(f"{key}: {len(value)} rows", flush=True)
                    if value:
                        for row in value[:5]:
                            print(f"{key} row:", json.dumps(row, ensure_ascii=False, default=str)[:1800], flush=True)
                elif isinstance(value, dict):
                    print(f"{key} keys:", list(value.keys())[:35], flush=True)
                    if key in ("income", "balance_sheet", "cash_flow", "cash_flows"):
                        print(f"{key} sample:", json.dumps(value, ensure_ascii=False, default=str)[:1800], flush=True)
            return response.ok and payload.get("status", "success") == "success" and payload.get("success", "true") in (True, "true", "success")
        print("Data sample:", json.dumps(data, ensure_ascii=False, default=str)[:2500], flush=True)
        return response.ok
    print("Payload type:", type(payload).__name__, flush=True)
    return response.ok

def run_dalal():
    if not dalal_key:
        print("\nDALALOS: secret DALAL_API_KEY is missing.", flush=True)
        return False
    url = f"https://mcp.dalalos.in/v1/stocks/{SYMBOL}/financials"
    try:
        r = requests.get(
            url,
            headers={"Authorization": f"Bearer {dalal_key}", "Accept": "application/json"},
            params={"period_type": "quarterly", "limit": 4, "statement_type": "consolidated"},
            timeout=TIMEOUT,
        )
        return summarize("DALALOS - ADANIPORTS quarterly consolidated financials", r)
    except requests.RequestException as exc:
        print("\nDALALOS request failed:", type(exc).__name__, str(exc)[:500], flush=True)
        return False

def run_fincrux():
    if not fincrux_key:
        print("\nFINCRUX: secret FINCRUX_API_KEY is missing.", flush=True)
        return False
    url = f"https://api.fincrux.org/api/financials/{SYMBOL}"
    try:
        r = requests.get(
            url,
            params={"api_key": fincrux_key, "statement_type": "consolidated"},
            headers={"Accept": "application/json"},
            timeout=TIMEOUT,
        )
        return summarize("FINCRUX - ADANIPORTS company financials", r)
    except requests.RequestException as exc:
        print("\nFINCRUX request failed:", type(exc).__name__, str(exc)[:500], flush=True)
        return False

print("FUNDAMENTALS API PILOT START - READ ONLY", flush=True)
print("Company: Adani Ports | NSE symbol:", SYMBOL, flush=True)
print("No Google Sheets, Telegram, or production monitor operations are performed.", flush=True)
results = {"DalalOS": run_dalal(), "Fincrux": run_fincrux()}
print("\n===== PILOT SUMMARY =====", flush=True)
for name, ok in results.items():
    print(f"{name}: {'PASS' if ok else 'CHECK'}", flush=True)
if not any(results.values()):
    sys.exit(1)
