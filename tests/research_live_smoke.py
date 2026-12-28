"""Optional live NSE smoke test; read-only and non-blocking in CI."""
from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
import sys

from research_engine.source_catalog import download_nse_report
from research_engine.market_data import parse_bhavcopy_csv, parse_bhavcopy_zip
from research_engine.security_master import parse_security_master_csv


def _download_latest(dataset: str, start: date, lookback: int) -> dict:
    failures = []
    for offset in range(lookback + 1):
        day = start - timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        try:
            return download_nse_report(dataset, day)
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            failures.append({"date": day.isoformat(), "status": status, "error": str(exc)[:180]})
            # Retry a dated report only when the exchange reports no file for
            # that date. Network failures, throttles and access denials stop.
            if status != 404:
                break
    raise RuntimeError(json.dumps({"dataset": dataset, "failures": failures[-5:]}))


def run(start: date, lookback: int) -> dict:
    report = {"as_of_search": start.isoformat(), "results": {}, "errors": {}}

    try:
        udiff = _download_latest("udiff_eod", start, lookback)
        rows = parse_bhavcopy_zip(udiff["content"], "NSE", udiff["url"])
        symbols = {row["symbol"] for row in rows if row["symbol"]}
        report["results"]["udiff_eod"] = {
            "trade_date": udiff["trade_date"], "rows": len(rows),
            "unique_symbols": len(symbols),
        }
        if len(rows) < 1000:
            raise RuntimeError("UDiFF file returned implausibly few records")
    except Exception as exc:
        report["errors"]["udiff_eod"] = str(exc)[:1500]

    target = {"GGBL", "TAC", "ORIANA"}
    try:
        sme = _download_latest("sme_eod", start, lookback)
        rows = parse_bhavcopy_csv(sme["content"], "NSE", sme["url"])
        symbols = {row["symbol"] for row in rows if row["symbol"]}
        missing = sorted(target - symbols)
        report["results"]["sme_eod"] = {
            "trade_date": sme["trade_date"], "rows": len(rows),
            "target_symbols_found": sorted(target & symbols),
            "target_symbols_missing": missing,
        }
        if missing:
            raise RuntimeError("Missing expected SME symbols: " + ", ".join(missing))
    except Exception as exc:
        report["errors"]["sme_eod"] = str(exc)[:1500]

    try:
        master = _download_latest("security_master", start, lookback)
        rows = parse_security_master_csv(
            master["content"], "NSE", date.fromisoformat(master["trade_date"])
        )
        by_symbol = {}
        for row in rows:
            if row["symbol"] in target:
                by_symbol.setdefault(row["symbol"], []).append({
                    "symbol": row["symbol"], "series": row["series"],
                    "segment": row["segment"], "isin": row["isin"],
                    "effective_from": row["effective_from"],
                    "effective_to": row["effective_to"],
                    "observed_on": row["observed_on"],
                })
        missing = sorted(symbol for symbol in target if not by_symbol.get(symbol))
        report["results"]["security_master"] = {
            "trade_date": master["trade_date"], "rows": len(rows),
            "target_security_records": by_symbol, "missing_symbols": missing,
        }
        if missing:
            raise RuntimeError("MII security master missing expected symbols: " + ", ".join(missing))
    except Exception as exc:
        report["errors"]["security_master"] = str(exc)[:1500]

    try:
        full = _download_latest("full_bhavcopy", start, lookback)
        rows = parse_bhavcopy_csv(full["content"], "NSE", full["url"])
        delivery_qty_rows = sum(row.get("delivery_qty") is not None for row in rows)
        delivery_pct_rows = sum(row.get("delivery_pct") is not None for row in rows)
        report["results"]["full_bhavcopy"] = {
            "trade_date": full["trade_date"], "rows": len(rows),
            "delivery_qty_rows": delivery_qty_rows,
            "delivery_pct_rows": delivery_pct_rows,
        }
        if not rows or not delivery_pct_rows:
            raise RuntimeError("Full Bhavcopy did not expose expected delivery fields")
    except Exception as exc:
        report["errors"]["full_bhavcopy"] = str(exc)[:1500]

    report["status"] = "PASS" if not report["errors"] else "PARTIAL_OR_FAILED"
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--lookback-days", type=int, default=10)
    args = parser.parse_args()
    result = run(date.fromisoformat(args.date), args.lookback_days)
    print("LIVE_NSE_SMOKE_RESULT=" + json.dumps(result, default=str, sort_keys=True))
    if result["status"] != "PASS":
        print("Live NSE validation did not pass all datasets.", file=sys.stderr)
        sys.exit(1)
