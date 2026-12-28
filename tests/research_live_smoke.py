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
            result = download_nse_report(dataset, day)
            result.pop("content")
            result["content"] = download_nse_report(dataset, day)["content"]
            return result
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            failures.append({"date": day.isoformat(), "status": status, "error": str(exc)[:180]})
            if status not in (None, 404):
                break
    raise RuntimeError(json.dumps({"dataset": dataset, "failures": failures[-5:]}))


def run(start: date, lookback: int) -> dict:
    report = {"as_of_search": start.isoformat(), "results": {}}

    # UDiFF regular segment.
    udiff = _download_latest("udiff_eod", start, lookback)
    raw = download_nse_report("udiff_eod", date.fromisoformat(udiff["trade_date"]))["content"]
    udiff_rows = parse_bhavcopy_zip(raw, "NSE", udiff["url"])
    symbols = {row["symbol"] for row in udiff_rows if row["symbol"]}
    report["results"]["udiff_eod"] = {
        "trade_date": udiff["trade_date"], "rows": len(udiff_rows),
        "unique_symbols": len(symbols), "sample_symbols": sorted(symbols)[:10],
    }
    if len(udiff_rows) < 1000:
        raise RuntimeError("UDiFF file returned implausibly few records")

    # NSE SME report; verify the three watchlist SME securities.
    sme = _download_latest("sme_eod", start, lookback)
    sme_raw = download_nse_report("sme_eod", date.fromisoformat(sme["trade_date"]))["content"]
    sme_rows = parse_bhavcopy_csv(sme_raw, "NSE", sme["url"])
    sme_symbols = {row["symbol"] for row in sme_rows if row["symbol"]}
    target = {"GGBL", "TAC", "ORIANA"}
    report["results"]["sme_eod"] = {
        "trade_date": sme["trade_date"], "rows": len(sme_rows),
        "target_symbols_found": sorted(target & sme_symbols),
        "target_symbols_missing": sorted(target - sme_symbols),
    }
    if not target.issubset(sme_symbols):
        raise RuntimeError("NSE SME report did not contain all expected active watchlist symbols")

    # Daily MII security master; verify identity metadata for the same SME stocks.
    master = _download_latest("security_master", start, lookback)
    master_raw = download_nse_report("security_master", date.fromisoformat(master["trade_date"]))["content"]
    master_rows = parse_security_master_csv(master_raw, "NSE", date.fromisoformat(master["trade_date"]))
    by_symbol = {}
    for row in master_rows:
        if row["symbol"] in target:
            by_symbol.setdefault(row["symbol"], []).append(row)
    missing = sorted(symbol for symbol in target if not by_symbol.get(symbol))
    report["results"]["security_master"] = {
        "trade_date": master["trade_date"], "rows": len(master_rows),
        "target_symbols": {symbol: by_symbol.get(symbol, []) for symbol in sorted(target)},
        "missing_symbols": missing,
    }
    if missing:
        raise RuntimeError("NSE MII security master missing expected SME securities")

    # Full Bhavcopy includes deliverable quantity / percentage columns.
    full = _download_latest("full_bhavcopy", start, lookback)
    full_raw = download_nse_report("full_bhavcopy", date.fromisoformat(full["trade_date"]))["content"]
    full_rows = parse_bhavcopy_csv(full_raw, "NSE", full["url"])
    delivery_rows = [row for row in full_rows if row.get("delivery_qty") is not None]
    delivery_pct_rows = [row for row in full_rows if row.get("delivery_pct") is not None]
    report["results"]["full_bhavcopy"] = {
        "trade_date": full["trade_date"], "rows": len(full_rows),
        "delivery_qty_rows": len(delivery_rows),
        "delivery_pct_rows": len(delivery_pct_rows),
    }
    if not full_rows or not delivery_pct_rows:
        raise RuntimeError("Full Bhavcopy did not expose expected market/delivery values")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--lookback-days", type=int, default=10)
    args = parser.parse_args()
    try:
        output = run(date.fromisoformat(args.date), args.lookback_days)
        print("LIVE_NSE_SMOKE_RESULT=" + json.dumps(output, default=str, sort_keys=True))
    except Exception as exc:
        print("LIVE_NSE_SMOKE_FAILED=" + str(exc), file=sys.stderr)
        raise
