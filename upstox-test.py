"""Read-only Upstox Company Fundamentals pilot for Adani Ports."""
import json
import os
import sys
import requests

BASE = "https://api.upstox.com/v2/fundamentals"
ISIN = "INE742F01042"
TOKEN = os.environ.get("UPSTOX_ACCESS_TOKEN")
if not TOKEN:
    print("ERROR: UPSTOX_ACCESS_TOKEN secret is not configured.", flush=True)
    sys.exit(2)

HEADERS = {"Accept": "application/json", "Authorization": f"Bearer {TOKEN}"}

def test(label, endpoint, params=None):
    print(f"\n===== {label} =====", flush=True)
    try:
        r = requests.get(f"{BASE}/{ISIN}/{endpoint}", headers=HEADERS,
                         params=params or {}, timeout=30)
        print("HTTP:", r.status_code, flush=True)
        try:
            payload = r.json()
        except ValueError:
            print("Non-JSON:", r.text[:1500], flush=True)
            return False
        print("API status:", payload.get("status"), flush=True)
        data = payload.get("data")
        if data is None:
            print(json.dumps(payload, ensure_ascii=False)[:2500], flush=True)
            return False
        if isinstance(data, dict):
            print("Keys:", list(data.keys()), flush=True)
            for k, v in data.items():
                if isinstance(v, list):
                    print(f"{k}: {len(v)} entries", flush=True)
                    print(json.dumps(v[:8], ensure_ascii=False, default=str)[:4000], flush=True)
                else:
                    print(f"{k}: {json.dumps(v, ensure_ascii=False, default=str)[:1000]}", flush=True)
        else:
            print(json.dumps(data[:10] if isinstance(data, list) else data,
                             ensure_ascii=False, default=str)[:4500], flush=True)
        return r.ok and payload.get("status") == "success"
    except requests.RequestException as e:
        print(f"REQUEST FAILED: {type(e).__name__}: {e}", flush=True)
        return False

print("UPSTOX FUNDAMENTALS PILOT START", flush=True)
print("Company: Adani Ports | ISIN:", ISIN, "| Basis: consolidated", flush=True)
tests = [
    ("Quarterly income statement", "income-statement",
     {"type":"consolidated","time_period":"quarterly","fs":"true"}),
    ("Yearly income statement", "income-statement",
     {"type":"consolidated","time_period":"yearly","fs":"true"}),
    ("Balance sheet", "balance-sheet", {"type":"consolidated","fs":"true"}),
    ("Cash flow", "cash-flow", {"type":"consolidated","fs":"true"}),
    ("Share holdings", "share-holdings", {}),
    ("Key ratios", "key-ratios", {}),
    ("Company profile", "profile", {}),
    ("Corporate actions", "corporate-actions", {}),
]
passed = sum(test(*item) for item in tests)
print(f"\nUPSTOX PILOT COMPLETE: {passed}/{len(tests)} endpoints returned API success",
      flush=True)
if passed == 0:
    sys.exit(1)
