"""Manual-only DalalOS broad-screen pilot.

Screens DalalOS's market universe, then intersects returned securities with a
locally supplied MainWatchlist export. This is candidate discovery, NOT proof
that every MainWatchlist company was covered by the screener.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

import requests

from provider_quota import CircuitOpen, ProviderQuotaLedger, QuotaExceeded

BASE_URL = "https://mcp.dalalos.in/v1/screen/query"
TIMEOUT_SECONDS = 25
MAX_PAGE_SIZE = 100
DEFAULT_MAX_ROWS = 250


def _normalise_watchlist(
    records: list[dict[str, Any]],
) -> tuple[set[str], set[str], dict[str, str | None], dict[str, str | None], list[dict]]:
    """Return watchlist identifiers plus bidirectional symbol/ISIN mappings."""
    symbol_to_isin: dict[str, str | None] = {}
    isin_to_symbol: dict[str, str | None] = {}
    conflicts: list[dict] = []

    for index, row in enumerate(records):
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or row.get("nse_symbol") or "").strip().upper()
        isin = str(row.get("isin") or "").strip().upper()
        if symbol:
            existing_isin = symbol_to_isin.get(symbol)
            if existing_isin and isin and existing_isin != isin:
                conflicts.append({
                    "source": "watchlist",
                    "type": "SYMBOL_HAS_MULTIPLE_ISINS",
                    "symbol": symbol,
                    "isins": sorted({existing_isin, isin}),
                    "row_index": index,
                })
            elif symbol not in symbol_to_isin or (not existing_isin and isin):
                symbol_to_isin[symbol] = isin or existing_isin
        if isin:
            existing_symbol = isin_to_symbol.get(isin)
            if existing_symbol and symbol and existing_symbol != symbol:
                conflicts.append({
                    "source": "watchlist",
                    "type": "ISIN_HAS_MULTIPLE_SYMBOLS",
                    "isin": isin,
                    "symbols": sorted({existing_symbol, symbol}),
                    "row_index": index,
                })
            elif isin not in isin_to_symbol or (not existing_symbol and symbol):
                isin_to_symbol[isin] = symbol or existing_symbol

    return set(symbol_to_isin), set(isin_to_symbol), symbol_to_isin, isin_to_symbol, conflicts


def validate_screen_page(payload: Any, expected_snapshot_id: int | None = None) -> dict:
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return {"status": "API_ERROR", "reason_code": payload.get("reason_code") if isinstance(payload, dict) else None}
    data = payload.get("data")
    if not isinstance(data, dict):
        return {"status": "SCHEMA_ERROR", "reason": "data object missing"}
    rows = data.get("results")
    pagination = data.get("pagination")
    snapshot = data.get("snapshot")
    if not isinstance(rows, list) or not isinstance(pagination, dict):
        return {"status": "SCHEMA_ERROR", "reason": "results or pagination missing"}
    snapshot_id = pagination.get("snapshot_id")
    if isinstance(snapshot_id, bool) or not isinstance(snapshot_id, int):
        return {"status": "SCHEMA_ERROR", "reason": "pagination.snapshot_id missing or invalid"}
    if expected_snapshot_id is not None and snapshot_id != expected_snapshot_id:
        return {"status": "SNAPSHOT_MISMATCH", "expected_snapshot_id": expected_snapshot_id,
                "returned_snapshot_id": snapshot_id}
    if any(not isinstance(row, dict) for row in rows):
        return {"status": "SCHEMA_ERROR", "reason": "results contains a non-object row"}
    has_more = pagination.get("has_more")
    if not isinstance(has_more, bool):
        return {"status": "SCHEMA_ERROR", "reason": "pagination.has_more must be a boolean"}
    returned = pagination.get("returned", len(rows))
    if isinstance(returned, bool) or not isinstance(returned, int) or returned != len(rows):
        return {"status": "SCHEMA_ERROR", "reason": "pagination.returned does not match results length"}
    total_matches = pagination.get("total_matches")
    if total_matches is not None and (
        isinstance(total_matches, bool) or not isinstance(total_matches, int) or total_matches < 0
    ):
        return {"status": "SCHEMA_ERROR", "reason": "pagination.total_matches must be a non-negative integer"}
    stale_raw = payload.get("stale")
    stale = stale_raw if isinstance(stale_raw, bool) else None
    return {
        "status": "PASS",
        "rows": rows,
        "snapshot_id": snapshot_id,
        "has_more": has_more,
        "total_matches": total_matches,
        "returned": returned,
        "snapshot": snapshot if isinstance(snapshot, dict) else {},
        "stale": stale,
        "as_of": payload.get("as_of"),
        "cached_at": payload.get("cached_at"),
        "data_age_seconds": payload.get("data_age_seconds"),
        "condition_counts": data.get("condition_counts"),
    }


def _request_page(
    ledger: ProviderQuotaLedger,
    api_key: str,
    body: dict,
    *,
    priority: bool = False,
) -> tuple[int | None, dict | None, dict | None, dict]:
    page_limit = int(body["limit"])
    # Published DalalOS pricing: bulk screens are approximately one credit per
    # 25 requested rows, with a minimum of two. Actual header charge reconciles it.
    reserve_units = max(2, math.ceil(page_limit / 25))
    cache_params = {key: value for key, value in body.items() if key != "cursor"}
    cache_key = ledger.cache_key("dalalos", "/screen/query", cache_params)
    cached = ledger.cache_get(cache_key)
    if cached is not None:
        return 200, cached, None, {"cache_hit": True, "quota_reserved": 0}

    try:
        window = ledger.reserve("dalalos", reserve_units, priority=priority)
    except QuotaExceeded:
        return None, None, {"status": "SKIPPED_QUOTA_EXHAUSTED", "retry_performed": False}, {
            "cache_hit": False, "quota_reserved": 0
        }
    except CircuitOpen:
        return None, None, {"status": "SKIPPED_CIRCUIT_OPEN", "retry_performed": False}, {
            "cache_hit": False, "quota_reserved": 0
        }

    response = None
    meta = {"cache_hit": False, "quota_reserved": reserve_units}
    try:
        response = requests.post(
            BASE_URL,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json",
                     "Content-Type": "application/json", "User-Agent": "StockIntel-Isolated-Screen-Pilot/1.0"},
            json=body,
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False,
        )
        status = int(response.status_code)
        headers = getattr(response, "headers", {}) or {}
        charged = headers.get("X-DalalOS-Credits-Charged")
        if charged is not None and str(charged).strip().isdigit():
            meta["credits_charged"] = int(str(charged).strip())
            ledger.reconcile_charge("dalalos", window, reserve_units, meta["credits_charged"])
        remaining = headers.get("X-DalalOS-Credits-Remaining")
        if remaining is not None and str(remaining).strip().isdigit():
            meta["credits_remaining"] = int(str(remaining).strip())
        if status != 200:
            ledger.record_http_outcome("dalalos", status)
            return status, None, {
                "status": "HTTP_ERROR", "http_status": status,
                "retry_performed": False,
                "error_category": "RATE_LIMITED_NO_RETRY" if status == 429 else "HTTP_ERROR",
            }, meta
        try:
            payload = response.json()
        except ValueError:
            return status, None, {"status": "INVALID_JSON", "retry_performed": False}, meta
        if not isinstance(payload, dict):
            return status, None, {"status": "INVALID_RESPONSE", "retry_performed": False}, meta
        if payload.get("status") == "success":
            ledger.cache_set(cache_key, "dalalos", payload, 6 * 60 * 60)
        return status, payload, None, meta
    except requests.RequestException as exc:
        return None, None, {
            "status": "NETWORK_ERROR", "error_type": type(exc).__name__,
            "retry_performed": False,
        }, meta
    finally:
        if response is not None:
            response.close()


def run(
    query: str,
    watchlist_records: list[dict[str, Any]],
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    page_size: int = MAX_PAGE_SIZE,
    priority: bool | None = None,
    ledger_path: str | Path | None = None,
) -> dict:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("A non-empty DalalOS screen query is required")
    if not 1 <= int(max_rows) <= 500:
        raise ValueError("max_rows must be between 1 and 500")
    if not 1 <= int(page_size) <= MAX_PAGE_SIZE:
        raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
    symbols, isins, symbol_to_isin, isin_to_symbol, watchlist_conflicts = _normalise_watchlist(watchlist_records)
    if not symbols and not isins:
        raise ValueError("watchlist_records must contain at least one symbol or ISIN")
    if watchlist_conflicts:
        return {
            "status": "REVIEW_WATCHLIST_IDENTITY_CONFLICTS",
            "provider": "DalalOS",
            "identity_conflicts": watchlist_conflicts,
            "pages_requested": 0,
            "production_changes": False,
        }

    api_key = os.getenv("DALAL_API_KEY", "").strip()
    if not api_key:
        return {"status": "SKIPPED_MISSING_SECRET", "provider": "DalalOS",
                "production_changes": False, "pages_requested": 0}
    if priority is None:
        priority = os.getenv("PROVIDER_PRIORITY_REQUEST", "false").strip().lower() in {"1", "true", "yes"}

    path = ledger_path or os.getenv("PROVIDER_LEDGER_PATH", ".stock_intel_provider_quota.sqlite3")
    ledger = ProviderQuotaLedger(path)
    rows: list[dict] = []
    page_reports: list[dict] = []
    snapshot_id: int | None = None
    total_matches = None
    offset = 0
    max_pages = math.ceil(max_rows / page_size)

    for _ in range(max_pages):
        limit = min(page_size, max_rows - len(rows))
        body = {
            "query": query.strip(),
            "dialect": "dalalos",
            "sort_by": "market_cap",
            "order": "desc",
            "limit": limit,
            "offset": offset,
            "include_condition_counts": True,
        }
        if snapshot_id is not None:
            body["snapshot_id"] = snapshot_id
        status, payload, error, meta = _request_page(ledger, api_key, body, priority=bool(priority))
        page_reports.append({"offset": offset, "limit": limit, "http_status": status,
                             "cache_hit": meta.get("cache_hit", False),
                             "quota_reserved": meta.get("quota_reserved", 0),
                             "credits_charged": meta.get("credits_charged"),
                             "error": error})
        if error:
            return {"status": error.get("status", "FAILED"), "provider": "DalalOS",
                    "pages_requested": len(page_reports), "page_reports": page_reports,
                    "rows_collected": len(rows), "production_changes": False}
        page = validate_screen_page(payload, snapshot_id)
        if page["status"] != "PASS":
            return {"status": page["status"], "provider": "DalalOS",
                    "pages_requested": len(page_reports), "page_reports": page_reports,
                    "rows_collected": len(rows), "production_changes": False}
        if snapshot_id is None:
            snapshot_id = page["snapshot_id"]
            total_matches = page["total_matches"]
        rows.extend(page["rows"])
        offset += len(page["rows"])
        if not page["has_more"] or not page["rows"]:
            break

    by_symbol: dict[str, dict] = {}
    by_isin: dict[str, dict] = {}
    conflicts: list[dict] = []
    identity_unverified: list[dict] = []
    provider_symbol_isin: dict[str, str] = {}
    for row_index, row in enumerate(rows):
        symbol = str(row.get("nse_symbol") or "").strip().upper()
        isin = str(row.get("isin") or "").strip().upper()
        row_conflict = False

        if symbol and isin:
            prior_isin = provider_symbol_isin.get(symbol)
            if prior_isin and prior_isin != isin:
                conflicts.append({
                    "source": "provider",
                    "type": "SYMBOL_HAS_MULTIPLE_ISINS",
                    "symbol": symbol,
                    "isins": sorted({prior_isin, isin}),
                    "row_index": row_index,
                })
                row_conflict = True
            else:
                provider_symbol_isin[symbol] = isin

        if symbol in symbols:
            expected_isin = symbol_to_isin.get(symbol)
            if expected_isin and not isin:
                identity_unverified.append({
                    "symbol": symbol,
                    "expected_isin": expected_isin,
                    "reason": "provider row omitted ISIN; symbol cannot be cross-checked",
                })
                row_conflict = True
            elif expected_isin and isin != expected_isin:
                conflicts.append({
                    "source": "provider",
                    "type": "WATCHLIST_SYMBOL_ISIN_MISMATCH",
                    "symbol": symbol,
                    "expected_isin": expected_isin,
                    "returned_isin": isin,
                })
                row_conflict = True

        if isin in isins:
            expected_symbol = isin_to_symbol.get(isin)
            if expected_symbol and not symbol:
                identity_unverified.append({
                    "isin": isin,
                    "expected_symbol": expected_symbol,
                    "reason": "provider row omitted NSE symbol; ISIN cannot be cross-checked",
                })
                row_conflict = True
            elif expected_symbol and symbol != expected_symbol:
                conflicts.append({
                    "source": "provider",
                    "type": "WATCHLIST_ISIN_SYMBOL_MISMATCH",
                    "isin": isin,
                    "expected_symbol": expected_symbol,
                    "returned_symbol": symbol,
                })
                row_conflict = True

        if row_conflict:
            continue
        if symbol in symbols:
            by_symbol[symbol] = row
        if isin in isins:
            by_isin[isin] = row

    matched: dict[str, dict] = {}
    for symbol, row in by_symbol.items():
        matched[f"symbol:{symbol}"] = row
    for isin, row in by_isin.items():
        matched[f"isin:{isin}"] = row

    matched_symbols = {key.split(":", 1)[1] for key in matched if key.startswith("symbol:")}
    matched_isins = {key.split(":", 1)[1] for key in matched if key.startswith("isin:")}
    missing_symbols = sorted(symbols - matched_symbols)
    missing_isins = sorted(isins - matched_isins)
    return {
        "status": (
            "REVIEW_CONFLICTS" if conflicts
            else "REVIEW_IDENTITY_INCOMPLETE" if identity_unverified
            else "PASS"
        ),
        "provider": "DalalOS",
        "query": query.strip(),
        "snapshot_id": snapshot_id,
        "total_matches_in_provider_screen": total_matches,
        "rows_collected": len(rows),
        "pages_requested": len(page_reports),
        "page_reports": page_reports,
        "matched_watchlist_symbols": sorted(matched_symbols),
        "matched_watchlist_isins": sorted(matched_isins),
        "missing_watchlist_symbols_in_sample": missing_symbols,
        "missing_watchlist_isins_in_sample": missing_isins,
        "identity_conflicts": conflicts,
        "identity_unverified": identity_unverified,
        "matched_rows": list(matched.values()),
        "stale_or_partial_warning": "This is a capped candidate screen over DalalOS's market universe, not a complete MainWatchlist fundamentals refresh. Missing from this sample does not mean missing from DalalOS coverage.",
        "priority_request": bool(priority),
        "production_changes": False,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Manual isolated DalalOS market screener pilot")
    parser.add_argument("--query", required=True, help="DalalOS/Screener expression")
    parser.add_argument("--watchlist-json", required=True, help="Local JSON list of {symbol, isin} records")
    parser.add_argument("--max-rows", type=int, default=DEFAULT_MAX_ROWS)
    parser.add_argument("--output", default="dalalos-screen-pilot-report.json")
    args = parser.parse_args()
    records = json.loads(Path(args.watchlist_json).read_text(encoding="utf-8"))
    report = run(args.query, records, max_rows=args.max_rows)
    Path(args.output).write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
