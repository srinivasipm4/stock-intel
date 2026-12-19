"""Read-only Finstack pilot for MTAR Technologies.

Fetches a small sample of financial datasets and prints diagnostics to the
GitHub Actions log. Does not access Google Sheets or change project data.
"""
import json
import logging
import sys
import traceback

import finstack as fs

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
SYMBOL = "MTARTECH"


def summarize(label, result):
    print(f"\\n===== {label} =====", flush=True)
    if result is None:
        print("Result: None", flush=True)
        return
    attrs = getattr(result, "attrs", {}) or {}
    print("Result type:", type(result).__name__, flush=True)
    print("Source:", attrs.get("source", "not supplied"), flush=True)
    print("Attempts:", json.dumps(attrs.get("attempts", []), default=str)[:3000], flush=True)
    print("Issues:", json.dumps(attrs.get("issues", []), default=str)[:3000], flush=True)
    if hasattr(result, "shape"):
        print("Shape:", result.shape, flush=True)
        print("Columns:", list(result.columns), flush=True)
        print("Sample:", result.head(8).to_string(index=False), flush=True)
    elif isinstance(result, (dict, list, tuple)):
        print("Sample:", json.dumps(result[:8] if isinstance(result, list) else result,
                                    default=str, ensure_ascii=False)[:6000], flush=True)
    else:
        print("Sample:", str(result)[:6000], flush=True)


print("FINSTACK PILOT START", flush=True)
print("Finstack version:", getattr(fs, "__version__", "not exposed"), flush=True)
print("Symbol:", SYMBOL, flush=True)

tests = [
    ("Quarterly results", lambda: fs.quarterly_results(SYMBOL)),
    ("Annual results", lambda: fs.annual_results(SYMBOL)),
    ("Balance sheet", lambda: fs.balance_sheet(SYMBOL)),
    ("Quarterly cash flow", lambda: fs.cash_flow(SYMBOL, quarterly=True)),
    ("Financial ratios", lambda: fs.moneycontrol(SYMBOL, "ratios")),
    ("Shareholding", lambda: fs.shareholding(SYMBOL)),
]

successes = 0
for label, fetcher in tests:
    try:
        result = fetcher()
        summarize(label, result)
        if result is not None and (not hasattr(result, "empty") or not result.empty):
            successes += 1
    except Exception as exc:
        print(f"\\n===== {label} FAILED =====", flush=True)
        print(f"{type(exc).__name__}: {exc}", flush=True)
        traceback.print_exc(limit=3)

print(f"\\nFINSTACK PILOT COMPLETE: {successes}/{len(tests)} datasets returned non-empty results",
      flush=True)
if successes == 0:
    sys.exit(1)
