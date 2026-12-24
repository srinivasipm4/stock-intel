"""Read-only AI fallback diagnostic on the first 25 MainWatchlist stocks."""
import importlib.util
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
module_path = Path(__file__).with_name("stock-intel.py")
spec = importlib.util.spec_from_file_location("stock_intel_module", module_path)
si = importlib.util.module_from_spec(spec)
spec.loader.exec_module(si)

def successes():
    return {k: int(v.get("successes", 0)) for k, v in si.AI_PROVIDER_USAGE.items()}

def successful_provider(before):
    return next((k for k, v in reversed(list(si.AI_PROVIDER_USAGE.items()))
                 if int(v.get("successes", 0)) > before.get(k, 0)), "NONE")

def main():
    started = time.monotonic()
    si.AI_PROVIDER_USAGE.clear()
    si.AI_PROVIDER_DISABLED.clear()
    si.NEWS_PROVIDER_USAGE.clear()
    si.NEWS_PROVIDER_DISABLED.clear()
    si.GEMINI_QUOTA_EXHAUSTED = False
    logging.info("AI_PROVIDER_DIAGNOSTIC mode=READ_ONLY sheet_writes=DISABLED telegram=DISABLED")
    sheet = si.connect_to_spreadsheet()
    stocks = si.get_main_watchlist_stocks(sheet)[:25]
    logging.info("AI_PROVIDER_DIAGNOSTIC selected=%s source=MainWatchlist sheet_order=first_25", len(stocks))
    results = []
    for i, stock in enumerate(stocks, 1):
        code = str(stock.get("CODE", "")).strip()
        name = str(stock.get("STOCK", code)).strip()
        company = str(stock.get("COMPANY", "")).strip()
        aliases = str(stock.get("ALIASES", "")).strip()
        weekly = si.parse_percentage(stock.get("Weekly % Change"))
        if weekly is None:
            weekly = 0.0
            logging.warning("Invalid weekly change for %s (%s); using 0.0 only in test prompt", name, code)
        before = successes()
        t0 = time.monotonic()
        try:
            # Empty news context deliberately isolates AI availability and fallback
            # behaviour; this test does not assess news-source coverage.
            output = si.analyze_weekly_stock_change(
                name, code, company, aliases, weekly, [],
                volume_metrics=None,
                sector=str(stock.get("Sector", "")).strip(),
                daily_change=si.parse_percentage(stock.get("Change"))
            )
            provider = successful_provider(before)
            status = "SUCCESS" if provider != "NONE" and isinstance(output, str) and output.strip() and "AI analysis unavailable" not in output else "FAILED"
            error = ""
        except Exception as exc:
            output, provider, status = "", successful_provider(before), "ERROR"
            error = f"{type(exc).__name__}: {exc}"
        elapsed = round(time.monotonic() - t0, 2)
        preview = str(output).strip()[:700]
        logging.info("AI_DIAGNOSTIC_RESULT index=%s code=%s stock=%s status=%s provider=%s elapsed_s=%s", i, code, name, status, provider, elapsed)
        if error:
            logging.error("AI_DIAGNOSTIC_ERROR code=%s error=%s", code, error)
        if preview:
            logging.info("AI_DIAGNOSTIC_OUTPUT code=%s preview=%s", code, preview)
        results.append({"index": i, "code": code, "stock": name, "weekly_change": weekly,
                        "status": status, "successful_provider": provider,
                        "elapsed_seconds": elapsed, "error": error, "analysis_preview": preview})
    si._log_ai_provider_usage_summary()
    report = {
        "run_type": "read_only_ai_provider_diagnostic",
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "stocks_requested": 25, "stocks_tested": len(results),
        "successes": sum(x["status"] == "SUCCESS" for x in results),
        "failures": sum(x["status"] != "SUCCESS" for x in results),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "provider_usage": si.AI_PROVIDER_USAGE,
        "provider_circuit_breakers": si.AI_PROVIDER_DISABLED,
        "results": results
    }
    Path("ai-provider-diagnostic.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logging.info("AI_DIAGNOSTIC_COMPLETE tested=%s success=%s failed=%s", report["stocks_tested"], report["successes"], report["failures"])

if __name__ == "__main__":
    main()
