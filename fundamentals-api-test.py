"""One-shot, isolated DalalOS/Fincrux financials API validation.

No retries are performed. In particular, HTTP 429 responses are recorded and
never retried because provider quotas may be small. This script does not write
to Google Sheets, Telegram, or production monitoring state.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

import requests

from provider_quota import CircuitOpen, ProviderQuotaLedger, QuotaExceeded

DALALOS_BASE = "https://mcp.dalalos.in/v1"
FINCRUX_BASE = "https://api.fincrux.org"
TIMEOUT_SECONDS = 25
USER_AGENT = "StockIntel-Isolated-Fundamentals-Test/1.0"


def _normalise_period(value: Any, *, exclude_fiscal_year_labels: bool = False) -> str | None:
    """Return a stable period label for common date, quarter and FY formats."""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ].+", text):
        try:
            from datetime import datetime
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            return None
    match = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
        except ValueError:
            return None
    match = re.fullmatch(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})", text)
    if match:
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1))).isoformat()
        except ValueError:
            return None
    match = re.fullmatch(r"(\d{4})[-/](0?[1-9]|1[0-2])", text)
    if match:
        return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}"
    match = re.fullmatch(r"([A-Za-z]{3,9})[ ._/-]+(\d{2,4})", text)
    if match:
        try:
            from datetime import datetime
            from calendar import monthrange
            year = int(match.group(2))
            year = year + 2000 if year < 100 else year
            parsed = datetime.strptime(match.group(1)[:3].title(), "%b")
            month = parsed.month
            # Financial statement column labels such as "Sep 2026" denote
            # a period-end date, not a month-only bucket.
            return date(year, month, monthrange(year, month)[1]).isoformat()
        except ValueError:
            return None
    for fmt in ("%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            from datetime import datetime
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    match = re.fullmatch(r"Q([1-4])\s*[- ]?\s*(FY)?\s*(\d{2,4})|(\d{4})\s*[-/]?\s*Q([1-4])", text, re.I)
    if match:
        if match.group(1):
            quarter = int(match.group(1))
            year = int(match.group(3))
            year = year + 2000 if year < 100 else year
            if match.group(2):
                # Indian fiscal years end in March: Q1 FY27 ends Jun 2026,
                # Q2 FY27 Sep 2026, Q3 FY27 Dec 2026, Q4 FY27 Mar 2027.
                end_year = year - 1 if quarter < 4 else year
                month = {1: 6, 2: 9, 3: 12, 4: 3}[quarter]
                from calendar import monthrange
                return date(end_year, month, monthrange(end_year, month)[1]).isoformat()
            month = {1: 3, 2: 6, 3: 9, 4: 12}[quarter]
            day = {1: 31, 2: 30, 3: 30, 4: 31}[quarter]
            return date(year, month, day).isoformat()
        year = int(match.group(4))
        quarter = int(match.group(5))
        month = {1: 3, 2: 6, 3: 9, 4: 12}[quarter]
        day = {1: 31, 2: 30, 3: 30, 4: 31}[quarter]
        return date(year, month, day).isoformat()
    match = re.fullmatch(r"FY\s*[- ]?\s*(\d{2,4})", text, re.I)
    if match:
        if exclude_fiscal_year_labels:
            return None
        year = int(match.group(1))
        year = year + 2000 if year < 100 else year
        return f"FY{year:04d}"
    return None



def _is_quarter_end_period(value: Any) -> bool:
    """Return True only for valid Indian calendar-quarter end dates."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return False
    from calendar import monthrange
    return parsed.month in {3, 6, 9, 12} and parsed.day == monthrange(parsed.year, parsed.month)[1]



def _period_metadata(rows: Any, *, exclude_fiscal_year_labels: bool = False) -> dict:
    """Extract periods from records, nested arrays, and row/column matrices.

    Fincrux publishes financial sections as arrays. Their rendered statement
    tables place reporting periods in column headers and line items in rows;
    the API schema does not fully specify the inner array layout. This parser
    therefore recognizes explicit header/row containers and two-dimensional
    row-major or date-first matrices, while retaining nested record support.
    """
    found: list[str] = []
    row_fields: set[str] = set()
    period_fields: set[str] = set()
    matrix_header_paths: set[str] = set()
    matrix_layouts: set[str] = set()
    matrix_row_count = 0
    objects_visited = 0
    nodes_visited = 0
    date_key_tokens = ("period", "date", "quarter", "year", "as_of")
    header_markers = {"category", "particular", "particulars", "metric", "metrics", "item", "line item", "description"}

    def add(value: Any, field: str, *, matrix_path: str | None = None) -> None:
        normalised = _normalise_period(
            value, exclude_fiscal_year_labels=exclude_fiscal_year_labels
        )
        if normalised:
            if normalised not in found:
                found.append(normalised)
            if field:
                period_fields.add(field)
            if matrix_path:
                matrix_header_paths.add(matrix_path)

    def is_scalar(value: Any) -> bool:
        return value is None or isinstance(value, (str, int, float, bool))

    def _row_periods(row: list[Any]) -> list[tuple[int, str]]:
        result: list[tuple[int, str]] = []
        for index, cell in enumerate(row):
            normalised = _normalise_period(
                cell, exclude_fiscal_year_labels=exclude_fiscal_year_labels
            )
            if normalised:
                result.append((index, normalised))
        return result

    def inspect_matrix(node: list[Any], path: str) -> None:
        nonlocal matrix_row_count
        matrix_rows = [row for row in node if isinstance(row, list)]
        if not matrix_rows:
            # Explicit header/column arrays can hold the dates directly.
            leaf = path.rsplit(".", 1)[-1].lower()
            if any(token in leaf for token in ("header", "column", "period")):
                for cell in node:
                    add(cell, leaf, matrix_path=path)
            return

        # Row-major: ["Category", "Dec 2024", ...] followed by metric rows.
        for header_index, header in enumerate(node[:4]):
            if not isinstance(header, list):
                continue
            header_periods = _row_periods(header)
            if not header_periods:
                continue
            first = str(header[0]).strip().lower() if header else ""
            has_label_header = first in header_markers
            max_period_index = max(index for index, _ in header_periods)
            data_rows = [
                row for row in node[header_index + 1:]
                if isinstance(row, list) and len(row) > max_period_index
                and row and not _normalise_period(
                    row[0], exclude_fiscal_year_labels=exclude_fiscal_year_labels
                )
            ]
            # One date is accepted only when the first header cell explicitly
            # identifies a metric/category column and at least one data row fits.
            if data_rows and (has_label_header or len(header_periods) >= 2):
                layout = "row_major_header_columns"
                matrix_layouts.add(layout)
                matrix_header_paths.add(f"{path}[{header_index}]")
                matrix_row_count += len(data_rows)
                for index, period in header_periods:
                    add(period, f"column[{index}]", matrix_path=f"{path}[{header_index}]")

        # Date-first / transposed matrix: first column contains periods.
        date_rows: list[tuple[int, str]] = []
        for row_index, row in enumerate(node[1:], start=1):
            if not isinstance(row, list) or len(row) < 2:
                continue
            normalised = _normalise_period(
                row[0], exclude_fiscal_year_labels=exclude_fiscal_year_labels
            )
            if normalised:
                date_rows.append((row_index, normalised))
        first_row = node[0] if node and isinstance(node[0], list) else []
        if date_rows and len(first_row) >= 2 and not _normalise_period(
            first_row[0], exclude_fiscal_year_labels=exclude_fiscal_year_labels
        ):
            metric_headers = [
                cell for cell in first_row[1:]
                if isinstance(cell, str) and cell.strip()
            ]
            if metric_headers:
                matrix_layouts.add("date_first_rows")
                matrix_header_paths.add(f"{path}[0]")
                matrix_row_count += len(date_rows)
                for _, period in date_rows:
                    add(period, "row[0]", matrix_path=path)

    def walk(node: Any, path: str = "root", depth: int = 0) -> None:
        nonlocal objects_visited, nodes_visited
        if depth > 16 or nodes_visited > 30000:
            return
        nodes_visited += 1
        if isinstance(node, list):
            inspect_matrix(node, path)
            for index, child in enumerate(node):
                walk(child, f"{path}[{index}]", depth + 1)
            return
        if not isinstance(node, dict):
            return
        objects_visited += 1
        for key, value in node.items():
            key_text = str(key)
            lower_key = key_text.lower()
            row_fields.add(key_text)
            # Some APIs use the period itself as a dynamic object key.
            add(key_text, key_text, matrix_path=None)
            if any(token in lower_key for token in date_key_tokens):
                if isinstance(value, list):
                    for cell in value:
                        add(cell, key_text, matrix_path=path + "." + key_text)
                else:
                    add(value, key_text)
            if isinstance(value, (dict, list)):
                walk(value, path + "." + key_text, depth + 1)

    walk(rows)
    return {
        "periods": found[:96],
        "row_field_names": sorted(row_fields)[:160],
        "period_field_names": sorted(period_fields),
        "objects_visited": objects_visited,
        "nodes_visited": nodes_visited,
        "matrix_layouts": sorted(matrix_layouts),
        "matrix_header_paths": sorted(matrix_header_paths)[:40],
        "matrix_data_row_count": matrix_row_count,
    }


def _matrix_metric_records(value: Any, *, exclude_fiscal_year_labels: bool = False) -> list[dict]:
    """Extract metric/period/value triples from common financial matrix layouts."""
    records: list[dict] = []
    seen: set[tuple[str, str, int | float]] = set()

    def number(cell: Any) -> int | float | None:
        from decimal import Decimal, InvalidOperation
        if isinstance(cell, bool) or cell is None:
            return None
        if isinstance(cell, int):
            return cell
        if isinstance(cell, float):
            return cell if cell == cell and abs(cell) != float("inf") else None
        if not isinstance(cell, str):
            return None
        text = cell.strip().replace(",", "").replace("₹", "").replace("Rs.", "").replace("Rs", "")
        if not text or text in {"-", "—", "NA", "N/A"} or "%" in text:
            return None
        negative = text.startswith("(") and text.endswith(")")
        text = text.strip("() ").replace(" ", "")
        try:
            result = Decimal(text)
            if not result.is_finite():
                return None
            if negative:
                result = -result
            return int(result) if result == result.to_integral_value() else float(result)
        except (InvalidOperation, ValueError):
            return None

    def consume(header: list[Any], data_rows: list[Any], path: str) -> None:
        header_periods = [
            (index, _normalise_period(cell, exclude_fiscal_year_labels=exclude_fiscal_year_labels))
            for index, cell in enumerate(header)
        ]
        header_periods = [(index, period) for index, period in header_periods if period]
        if not header_periods:
            return
        first = str(header[0]).strip().lower() if header else ""
        if first not in {"category", "particular", "particulars", "metric", "metrics", "item", "line item", "description"} and len(header_periods) < 2:
            return
        max_index = max(index for index, _ in header_periods)
        for row in data_rows:
            if not isinstance(row, list) or len(row) <= max_index or not row:
                continue
            metric = str(row[0]).strip()
            if not metric or _normalise_period(metric, exclude_fiscal_year_labels=exclude_fiscal_year_labels):
                continue
            for index, period in header_periods:
                if index >= len(row):
                    continue
                amount = number(row[index])
                if amount is None:
                    continue
                key = (metric.casefold(), period, amount)
                if key not in seen:
                    seen.add(key)
                    records.append({
                        "metric": metric,
                        "period": period,
                        "value": amount,
                        "source_path": path,
                    })

    def walk(node: Any, path: str = "root", depth: int = 0) -> None:
        if depth > 12:
            return
        if isinstance(node, list):
            if node and isinstance(node[0], list):
                for header_index, header in enumerate(node[:4]):
                    if isinstance(header, list):
                        consume(header, node[header_index + 1:], f"{path}[{header_index}]")
                # Date-first/transposed matrix: first row names metrics and
                # subsequent rows begin with a reporting period.
                header = node[0]
                for row in node[1:]:
                    if not isinstance(row, list) or len(row) < 2:
                        continue
                    period = _normalise_period(
                        row[0], exclude_fiscal_year_labels=exclude_fiscal_year_labels
                    )
                    if not period:
                        continue
                    for column_index, metric_name in enumerate(header[1:], start=1):
                        if column_index >= len(row) or not isinstance(metric_name, str):
                            continue
                        amount = number(row[column_index])
                        metric = metric_name.strip()
                        if not metric or amount is None:
                            continue
                        key = (metric.casefold(), period, amount)
                        if key not in seen:
                            seen.add(key)
                            records.append({
                                "metric": metric, "period": period, "value": amount,
                                "source_path": path + "[0]",
                            })
            for index, child in enumerate(node):
                walk(child, f"{path}[{index}]", depth + 1)
        elif isinstance(node, dict):
            headers = node.get("headers", node.get("columns"))
            rows = node.get("rows", node.get("data", node.get("values")))
            if isinstance(headers, list) and isinstance(rows, list):
                consume(headers, rows, path + ".headers")
            for key, child in node.items():
                if isinstance(child, (dict, list)):
                    walk(child, path + "." + str(key), depth + 1)

    walk(value)
    return records

def _shape_metadata(value: Any, *, max_depth: int = 3) -> dict:
    """Describe JSON structure without emitting financial values or secrets."""
    type_counts: dict[str, int] = {}
    object_keys: set[str] = set()
    paths: set[str] = set()

    def walk(node: Any, path: str, depth: int) -> None:
        kind = (
            "null" if node is None else "object" if isinstance(node, dict)
            else "array" if isinstance(node, list) else "boolean" if isinstance(node, bool)
            else "number" if isinstance(node, (int, float)) else "string"
        )
        type_counts[kind] = type_counts.get(kind, 0) + 1
        if path:
            paths.add(path)
        if depth >= max_depth:
            return
        if isinstance(node, dict):
            for key, child in node.items():
                safe_key = str(key)[:100]
                object_keys.add(safe_key)
                walk(child, f"{path}.{safe_key}" if path else safe_key, depth + 1)
        elif isinstance(node, list):
            for child in node[:3]:
                walk(child, f"{path}[]", depth + 1)

    root_path = "array" if isinstance(value, list) else "object" if isinstance(value, dict) else ""
    walk(value, root_path, 0)
    return {
        "root_type": "object" if isinstance(value, dict) else "array" if isinstance(value, list) else type(value).__name__,
        "type_counts_sampled": type_counts,
        "object_keys": sorted(object_keys)[:120],
        "paths_sampled": sorted(paths)[:160],
    }


def _period_values(rows: Any) -> list[str]:
    return _period_metadata(rows)["periods"]


def _http_failure(provider: str, status_code: int) -> dict:
    if status_code == 429:
        category = "RATE_LIMITED_NO_RETRY"
    elif status_code in (401, 403):
        category = "AUTHENTICATION_OR_PERMISSION_ERROR"
    elif status_code == 402:
        category = "PLAN_OR_CREDIT_LIMIT"
    elif status_code == 404:
        category = "NOT_FOUND_OR_CONSOLIDATED_DATA_UNAVAILABLE"
    else:
        category = "HTTP_ERROR"
    return {
        "provider": provider,
        "status": "FAILED",
        "http_status": status_code,
        "error_category": category,
        "retry_performed": False,
    }


def _timestamp_age_metadata(value: Any) -> dict:
    """Calculate age only when the provider timestamp includes a timezone."""
    if not isinstance(value, str) or not value.strip():
        return {"timestamp_status": "MISSING", "age_seconds": None}
    from datetime import datetime, timezone
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return {"timestamp_status": "INVALID", "age_seconds": None}
    if parsed.tzinfo is None:
        return {"timestamp_status": "TIMEZONE_MISSING", "age_seconds": None}
    age = (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()
    return {
        "timestamp_status": "VALID_TIMEZONE_AWARE",
        "age_seconds": round(age, 2),
        "clock_skew_seconds": round(abs(age), 2) if age < 0 else 0,
    }


def _section_row_count(value: Any) -> int | None:
    if isinstance(value, list):
        # Count actual row-like entries, not empty wrapper arrays.
        return sum(1 for row in value if isinstance(row, (dict, list)) and len(row) > 0)
    if isinstance(value, dict):
        rows = value.get("rows", value.get("data", value.get("values")))
        if isinstance(rows, list):
            return sum(1 for row in rows if isinstance(row, (dict, list)) and len(row) > 0)
    return None


def _section_schema_valid(value: Any) -> bool:
    if isinstance(value, list):
        return True
    if isinstance(value, dict):
        headers = value.get("headers", value.get("columns"))
        rows = value.get("rows", value.get("data", value.get("values")))
        return isinstance(headers, list) and isinstance(rows, list)
    return False


def _optional_bool(value: Any) -> bool | None:
    """Parse provider boolean flags without treating non-empty strings as True."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "1", "yes"}:
            return True
        if text in {"false", "0", "no"}:
            return False
    return None


def validate_dalalos_payload(payload: dict, symbol: str, expected_basis: str = "consolidated") -> dict:
    if not isinstance(payload, dict):
        return {"provider": "DalalOS", "status": "INVALID_RESPONSE", "reason": "JSON root is not an object"}
    if payload.get("status") != "success" or not isinstance(payload.get("data"), dict):
        return {
            "provider": "DalalOS", "status": "API_ERROR",
            "reason_code": payload.get("reason_code"),
            "error_present": bool(payload.get("error")),
        }
    data = payload["data"]
    freshness = payload.get("freshness")
    if not isinstance(freshness, dict):
        freshness = data.get("freshness") if isinstance(data.get("freshness"), dict) else {}
    scope = data.get("statement_scope")
    if not isinstance(scope, dict):
        scope = {}
    actual_symbol = str(data.get("nse_symbol") or "").upper()
    served_basis = str(data.get("statement_type") or scope.get("served") or "").lower()
    periods = data.get("periods")
    if not isinstance(periods, list):
        periods = []
    period_rows = [row for row in periods if isinstance(row, dict)]
    period_ends: list[str] = []
    for row in period_rows:
        period_end = _normalise_period(row.get("period_end"))
        if _is_quarter_end_period(period_end):
            period_ends.append(period_end)
    latest = period_rows[0] if period_rows else {}
    period_values = []
    for row in period_rows:
        normalized_end = _normalise_period(row.get("period_end"))
        if not _is_quarter_end_period(normalized_end):
            continue
        period_values.append({
            "period_end": normalized_end,
            "period_start": row.get("period_start"),
            "months": row.get("months"),
            "flow_basis": row.get("flow_basis"),
            "balance_sheet_as_of": _normalise_period(row.get("balance_sheet_as_of")),
            "income": row.get("income") if isinstance(row.get("income"), dict) else {},
            "balance_sheet": row.get("balance_sheet") if isinstance(row.get("balance_sheet"), dict) else {},
            "cash_flow": row.get("cash_flow") if isinstance(row.get("cash_flow"), dict) else {},
            "cash_flow_available": row.get("cash_flow_available"),
        })
    identity_ok = actual_symbol == symbol.upper()
    basis_ok = served_basis == expected_basis.lower()
    period_type = str(data.get("period_type") or "").strip().lower()
    period_type_ok = period_type == "quarterly"
    periods_ok = bool(period_ends)
    invalid_period_end_count = sum(
        1 for row in period_rows
        if not _is_quarter_end_period(_normalise_period(row.get("period_end")))
    )
    # Fail conservatively if either authoritative envelope or detailed
    # freshness metadata explicitly flags stale data.
    stale_values = (_optional_bool(payload.get("stale")), _optional_bool(freshness.get("stale")))
    stale_value = True if True in stale_values else (
        False if False in stale_values else None
    )
    cache_age = payload.get("data_age_seconds")
    if isinstance(cache_age, bool) or not isinstance(cache_age, (int, float)):
        cache_age = None
    cache_freshness_status = (
        "STALE" if stale_value is True
        else "FRESH" if stale_value is False
        else "UNKNOWN"
    )
    latest_income = latest.get("income") if isinstance(latest.get("income"), dict) else {}
    latest_balance = latest.get("balance_sheet") if isinstance(latest.get("balance_sheet"), dict) else {}
    latest_cash_flow = latest.get("cash_flow") if isinstance(latest.get("cash_flow"), dict) else {}
    return {
        "provider": "DalalOS",
        "status": "PASS" if identity_ok and basis_ok and period_type_ok and periods_ok else "VALIDATION_FAILED",
        "company": data.get("name"),
        "requested_symbol": symbol.upper(),
        "returned_symbol": actual_symbol,
        "isin": data.get("isin"),
        "bse_code": data.get("bse_code"),
        "sector": data.get("sector"),
        "industry": data.get("industry"),
        "requested_basis": expected_basis.lower(),
        "served_basis": served_basis,
        "statement_scope": scope,
        "period_type": period_type,
        "period_type_ok": period_type_ok,
        "currency": data.get("currency") or payload.get("currency"),
        "period_count": len(period_rows),
        "invalid_quarter_end_count": invalid_period_end_count,
        "period_ends": sorted(set(period_ends), reverse=True),
        "period_values": period_values,
        "latest_period": latest.get("period_end"),
        "latest_source": latest.get("source"),
        "latest_data_basis": latest.get("data_basis"),
        "latest_income_fields": sorted(latest_income.keys()),
        "latest_balance_sheet_fields": sorted(latest_balance.keys()),
        "latest_cash_flow_fields": sorted(latest_cash_flow.keys()),
        "latest_income_values": latest_income,
        "latest_balance_sheet_values": latest_balance,
        "latest_cash_flow_values": latest_cash_flow,
        "as_of": payload.get("as_of") or data.get("as_of"),
        "cached_at": payload.get("cached_at"),
        "data_age_seconds": cache_age,
        "cache_freshness_status": cache_freshness_status,
        # Backward-compatible alias retained for existing report consumers.
        "freshness_status": cache_freshness_status,
        "stale": stale_value,
        "reason_code": payload.get("reason_code"),
        "freshness_reason": freshness.get("reason_text") or freshness.get("reason"),
        "freshness_reason_codes": (
            freshness.get("reason_codes") if isinstance(freshness.get("reason_codes"), list) else []
        ),
        "freshness_period_as_of": (freshness.get("period") or {}).get("as_of") if isinstance(freshness.get("period"), dict) else None,
        "freshness_period_label": (freshness.get("period") or {}).get("label") if isinstance(freshness.get("period"), dict) else None,
        "freshness_filed_at": (freshness.get("period") or {}).get("filed_at") if isinstance(freshness.get("period"), dict) else None,
        "source_check_status": (freshness.get("source_check") or {}).get("status") if isinstance(freshness.get("source_check"), dict) else None,
        "newer_filing_present": bool(freshness.get("newer_filing")) if "newer_filing" in freshness else None,
        "identity_ok": identity_ok,
        "basis_ok": basis_ok,
        "periods_ok": periods_ok,
    }


def validate_fincrux_payload(payload: dict, symbol: str, expected_basis: str = "consolidated") -> dict:
    if not isinstance(payload, dict):
        return {"provider": "Fincrux", "status": "INVALID_RESPONSE", "reason": "JSON root is not an object"}
    if str(payload.get("success", "")).lower() not in {"true", "1"}:
        return {
            "provider": "Fincrux", "status": "API_ERROR",
            "message_present": bool(payload.get("message")),
        }
    data = payload.get("data")
    if not isinstance(data, dict):
        return {"provider": "Fincrux", "status": "SCHEMA_ERROR", "reason": "data object is missing"}
    actual_symbol = str(payload.get("trading_symbol") or "").upper()
    served_basis = str(data.get("statement_type") or "").lower()
    quarterly_key = "quarterly_results" if "quarterly_results" in data else (
        "quaterly_results" if "quaterly_results" in data else None
    )
    sections = {
        "quarterly_results": quarterly_key,
        "profit_and_loss": "profit_and_loss",
        "balance_sheet": "balance_sheet",
        "cash_flows": "cash_flows",
        "ratios": "ratios",
        "shareholding_quarterly": "shareholding_quarterly",
        "shareholding_yearly": "shareholding_yearly",
    }
    section_counts: dict[str, int | None] = {}
    section_row_counts: dict[str, int | None] = {}
    section_periods: dict[str, list[str]] = {}
    section_row_fields: dict[str, list[str]] = {}
    section_period_fields: dict[str, list[str]] = {}
    section_shapes: dict[str, dict] = {}
    section_objects_visited: dict[str, int] = {}
    section_matrix_layouts: dict[str, list[str]] = {}
    section_matrix_metric_records: dict[str, list[dict]] = {}
    invalid_sections: list[str] = []
    for logical_name, actual_key in sections.items():
        if actual_key is None or actual_key not in data:
            invalid_sections.append(logical_name)
            section_counts[logical_name] = None
            section_row_counts[logical_name] = None
            section_periods[logical_name] = []
            continue
        value = data.get(actual_key)
        if not _section_schema_valid(value):
            invalid_sections.append(logical_name)
            section_counts[logical_name] = None
            section_row_counts[logical_name] = None
            section_periods[logical_name] = []
            continue
        if isinstance(value, list):
            section_counts[logical_name] = len(value)
        else:
            rows = value.get("rows", value.get("data", value.get("values", [])))
            section_counts[logical_name] = len(rows) if isinstance(rows, list) else 0
        section_row_counts[logical_name] = _section_row_count(value)
        metadata = _period_metadata(
            value,
            exclude_fiscal_year_labels=logical_name in {"quarterly_results", "shareholding_quarterly"},
        )
        section_periods[logical_name] = metadata["periods"]
        section_row_fields[logical_name] = metadata["row_field_names"]
        section_period_fields[logical_name] = metadata["period_field_names"]
        section_objects_visited[logical_name] = metadata["objects_visited"]
        section_matrix_layouts[logical_name] = metadata["matrix_layouts"]
        section_matrix_metric_records[logical_name] = _matrix_metric_records(
            value,
            exclude_fiscal_year_labels=logical_name in {"quarterly_results", "shareholding_quarterly"},
        )
        section_shapes[logical_name] = _shape_metadata(value, max_depth=6)
    identity_ok = actual_symbol == symbol.upper()
    basis_ok = served_basis == expected_basis.lower()
    schema_ok = not invalid_sections
    core_sections = ("quarterly_results", "profit_and_loss", "balance_sheet", "cash_flows")
    has_financial_rows = any((section_row_counts.get(key) or 0) > 0 for key in core_sections)
    reporting_periods = sorted({
        period for key in core_sections for period in section_periods.get(key, [])
    })
    quarterly_periods = section_periods.get("quarterly_results", [])
    quarterly_period_ends = [
        period for period in quarterly_periods if _is_quarter_end_period(period)
    ]
    invalid_quarterly_period_count = len(quarterly_periods) - len(quarterly_period_ends)
    has_reporting_periods = bool(reporting_periods)
    has_quarterly_periods = bool(quarterly_period_ends)
    financial_data_ok = has_financial_rows and has_reporting_periods and has_quarterly_periods
    last_updated_at = data.get("last_updated_at") or payload.get("last_updated_at") or payload.get("last_updated")
    updated_age = _timestamp_age_metadata(last_updated_at)
    unit_metadata = _fincrux_unit_metadata(data, payload)
    return {
        "provider": "Fincrux",
        "status": "PASS" if identity_ok and basis_ok and schema_ok and financial_data_ok else "VALIDATION_FAILED",
        "api_envelope_status": "SUCCESS",
        "schema_status": "PASS" if schema_ok else "SCHEMA_FAILED",
        "financial_data_status": "PASS" if financial_data_ok else "FINANCIAL_DATA_FAILED",
        "company": payload.get("company") or payload.get("company_name"),
        "requested_symbol": symbol.upper(),
        "returned_symbol": actual_symbol,
        "requested_basis": expected_basis.lower(),
        "served_basis": served_basis,
        "last_updated_at": last_updated_at,
        "last_updated_timestamp_status": updated_age["timestamp_status"],
        "last_updated_age_seconds": updated_age.get("age_seconds"),
        "last_updated_clock_skew_seconds": updated_age.get("clock_skew_seconds"),
        "quarterly_section_key": quarterly_key,
        "section_counts": section_counts,
        "section_row_counts": section_row_counts,
        "section_periods": section_periods,
        "section_row_fields": section_row_fields,
        "section_period_fields": section_period_fields,
        "section_objects_visited": section_objects_visited,
        "section_matrix_layouts": section_matrix_layouts,
        "section_matrix_metric_records": section_matrix_metric_records,
        "section_shapes": section_shapes,
        "missing_or_invalid_sections": invalid_sections,
        "has_financial_rows": has_financial_rows,
        "reporting_period_count": len(reporting_periods),
        "reporting_periods": reporting_periods,
        "has_reporting_periods": has_reporting_periods,
        "quarterly_results_period_count": len(quarterly_periods),
        "valid_quarterly_period_end_count": len(quarterly_period_ends),
        "invalid_quarterly_period_count": invalid_quarterly_period_count,
        "has_quarterly_periods": has_quarterly_periods,
        "identity_ok": identity_ok,
        "basis_ok": basis_ok,
        "schema_ok": schema_ok,
        "financial_data_ok": financial_data_ok,
        "data_currency": data.get("currency") or payload.get("currency"),
        "data_unit": data.get("unit") or data.get("units") or payload.get("unit") or payload.get("units"),
        "data_scale": data.get("scale") or data.get("unit_scale") or payload.get("scale"),
        "unit_metadata": unit_metadata,
    }


def _fincrux_unit_metadata(data: dict, payload: dict) -> dict:
    """Resolve only explicitly declared INR currency and scale metadata."""
    raw_unit = (
        data.get("unit") or data.get("units") or data.get("value_unit")
        or payload.get("unit") or payload.get("units")
    )
    raw_scale = data.get("scale") or data.get("unit_scale") or payload.get("scale")
    raw_currency = data.get("currency") or payload.get("currency")
    unit_text = str(raw_unit or "").strip().lower().replace("₹", "inr")
    currency_text = str(raw_currency or "").strip().upper()
    if currency_text in {"₹", "RUPEE", "RUPEES", "INDIAN RUPEE", "INDIAN RUPEES"}:
        currency = "INR"
    elif currency_text.startswith("INR"):
        currency = "INR"
    elif currency_text:
        currency = currency_text
    elif "inr" in unit_text or "rupee" in unit_text:
        currency = "INR"
    else:
        currency = None

    multiplier = None
    scale_label = None
    if isinstance(raw_scale, (int, float)) and not isinstance(raw_scale, bool):
        if raw_scale > 0:
            multiplier = float(raw_scale)
            scale_label = f"explicit_multiplier_{raw_scale:g}"
    elif raw_scale:
        scale_text = str(raw_scale).strip().lower()
        scale_map = {
            "rupee": 1, "rupees": 1, "inr": 1, "unit": 1, "units": 1,
            "lakh": 100_000, "lakhs": 100_000, "inr lakh": 100_000,
            "crore": 10_000_000, "crores": 10_000_000, "cr": 10_000_000,
            "inr crore": 10_000_000, "inr cr": 10_000_000,
            "million": 1_000_000, "inr million": 1_000_000,
            "billion": 1_000_000_000, "inr billion": 1_000_000_000,
        }
        if scale_text in scale_map:
            multiplier = scale_map[scale_text]
            scale_label = scale_text

    if multiplier is None and unit_text:
        scale_patterns = (
            (("crore", "crores", "inr cr", "cr."), 10_000_000, "INR_CRORE"),
            (("lakh", "lakhs"), 100_000, "INR_LAKH"),
            (("million",), 1_000_000, "INR_MILLION"),
            (("billion",), 1_000_000_000, "INR_BILLION"),
        )
        for tokens, factor, label in scale_patterns:
            if any(token in unit_text for token in tokens):
                multiplier = factor
                scale_label = label
                break
        if multiplier is None and unit_text in {"inr", "rupee", "rupees", "inr rupees"}:
            multiplier = 1
            scale_label = "INR"

    # A scale such as "crore" does not identify the currency. Do not convert
    # it to rupees unless INR is explicitly identified by the currency or unit.
    resolved = multiplier is not None and currency == "INR"
    return {
        "raw_unit": raw_unit,
        "raw_scale": raw_scale,
        "currency": currency,
        "to_inr_multiplier": multiplier if resolved else None,
        "scale_label": scale_label,
        "status": "RESOLVED" if resolved else "UNKNOWN_OR_UNSUPPORTED",
    }

def _infer_fincrux_unit_from_dalalos(dalal_report: dict, fincrux_report: dict) -> dict:
    """Infer a missing Fincrux scale only from repeated same-period financial anchors.

    This is deliberately evidence-gated: INR must be explicit on DalalOS, at
    least four independent line items must agree across at least three common
    periods, and every point must be within 0.1% after applying one candidate
    scale. The result remains labelled as inferred, never as provider-declared.
    """
    if str(dalal_report.get("currency") or "").strip().upper() != "INR":
        return {
            "status": "UNKNOWN_OR_UNSUPPORTED",
            "reason": "DalalOS did not explicitly identify INR; cross-provider currency inference is not permitted.",
        }

    declared_currency = str(
        fincrux_report.get("data_currency")
        or (fincrux_report.get("unit_metadata") or {}).get("currency")
        or ""
    ).strip().upper()
    declared_unit = str(
        (fincrux_report.get("unit_metadata") or {}).get("raw_unit") or ""
    ).strip().upper()
    if declared_currency and declared_currency != "INR":
        return {
            "status": "UNKNOWN_OR_UNSUPPORTED",
            "reason": f"Fincrux explicitly declared non-INR currency {declared_currency}; INR inference is prohibited.",
        }
    if any(token in declared_unit for token in ("USD", "EUR", "GBP", "DOLLAR", "EURO", "POUND")):
        return {
            "status": "UNKNOWN_OR_UNSUPPORTED",
            "reason": "Fincrux unit text identifies a non-INR currency; INR inference is prohibited.",
        }

    dalal_periods = {
        row.get("period_end"): row
        for row in dalal_report.get("period_values", [])
        if isinstance(row, dict) and row.get("period_end")
    }
    fincrux_sections = fincrux_report.get("section_matrix_metric_records") or {}
    quarterly_records = fincrux_sections.get("quarterly_results", [])
    # Net profit is deliberately excluded as a scale anchor because group
    # profit and profit attributable to owners can differ by definition.
    anchors = {
        "sales": ("sales", "revenue_from_operations"),
        "interest": ("interest", "interest_expense"),
        "depreciation": ("depreciation", "depreciation"),
        "profit before tax": ("profit_before_tax", "pretax_income_after_associates"),
    }

    # Count each metric/period pair once. If duplicate tables disagree for the
    # same pair, exclude that pair rather than letting duplicate rows inflate
    # the evidence threshold.
    values_by_pair: dict[tuple[str, str], set[int | float]] = {}
    for record in quarterly_records:
        metric = str(record.get("metric", "")).strip().casefold()
        period = record.get("period")
        value = record.get("value")
        if metric in anchors and isinstance(period, str) and isinstance(value, (int, float)) and not isinstance(value, bool):
            values_by_pair.setdefault((metric, period), set()).add(value)
    unique_anchor_records = [
        {"metric": metric, "period": period, "value": next(iter(values))}
        for (metric, period), values in values_by_pair.items()
        if len(values) == 1
    ]

    candidates = []
    for factor, label in (
        (1, "INR"),
        (1_000, "INR_THOUSAND"),
        (100_000, "INR_LAKH"),
        (1_000_000, "INR_MILLION"),
        (10_000_000, "INR_CRORE"),
        (1_000_000_000, "INR_BILLION"),
    ):
        matches = []
        matched_metrics = set()
        matched_periods = set()
        for record in unique_anchor_records:
            metric = str(record.get("metric", "")).strip().casefold()
            if metric not in anchors:
                continue
            period = record.get("period")
            dalal_row = dalal_periods.get(period)
            if not dalal_row:
                continue
            metric_name, dalal_field = anchors[metric]
            income = dalal_row.get("income")
            if not isinstance(income, dict):
                continue
            dalal_value = income.get(dalal_field)
            fincrux_value = record.get("value")
            if (
                isinstance(dalal_value, bool)
                or not isinstance(dalal_value, (int, float))
                or isinstance(fincrux_value, bool)
                or not isinstance(fincrux_value, (int, float))
                or dalal_value == 0
            ):
                continue
            converted = fincrux_value * factor
            relative_error = abs(converted - dalal_value) / abs(dalal_value)
            matches.append({
                "metric": metric_name,
                "period": period,
                "fincrux_value": fincrux_value,
                "dalalos_value_in_inr": dalal_value,
                "candidate_value_in_inr": converted,
                "relative_difference": relative_error,
            })
            matched_metrics.add(metric_name)
            matched_periods.add(period)
        periods_per_metric: dict[str, set[str]] = {}
        for row in matches:
            periods_per_metric.setdefault(row["metric"], set()).add(row["period"])
        if (
            len(matches) >= 12
            and len(matched_metrics) >= 4
            and len(matched_periods) >= 3
            and all(len(periods_per_metric.get(metric, set())) >= 3 for metric in matched_metrics)
            and max((row["relative_difference"] for row in matches), default=1) <= 0.001
        ):
            candidates.append({
                "to_inr_multiplier": factor,
                "scale_label": label,
                "matches": matches,
                "matched_metric_count": len(matched_metrics),
                "matched_period_count": len(matched_periods),
                "matched_value_count": len(matches),
                "periods_per_metric": {
                    key: len(value) for key, value in sorted(periods_per_metric.items())
                },
                "max_relative_difference": max(row["relative_difference"] for row in matches),
            })

    if len(candidates) != 1:
        return {
            "status": "UNKNOWN_OR_UNSUPPORTED",
            "reason": (
                "No unique scale passed the cross-provider evidence threshold."
                if not candidates else
                "More than one scale passed the cross-provider evidence threshold."
            ),
            "candidate_count": len(candidates),
        }

    candidate = candidates[0]
    return {
        "status": "INFERRED_BY_CROSS_PROVIDER",
        "currency": "INR",
        "raw_unit": None,
        "raw_scale": None,
        "to_inr_multiplier": candidate["to_inr_multiplier"],
        "scale_label": candidate["scale_label"] + "_INFERRED",
        "inference_method": "same-issuer same-period multi-metric cross-provider corroboration",
        "evidence_threshold": {
            "minimum_value_matches": 12,
            "minimum_distinct_metrics": 4,
            "minimum_distinct_periods": 3,
            "minimum_periods_per_metric": 3,
            "maximum_relative_difference": 0.001,
        },
        "evidence": candidate,
        "warning": "Scale is inferred from DalalOS INR values, not declared in the Fincrux API response. Retain this distinction in every downstream use.",
    }


def reconcile_financial_values(dalal_report: dict, fincrux_report: dict) -> dict:
    """Reconcile only exact-period figures with declared or strongly corroborated units.

    The result distinguishes provider-declared units from cross-provider
    inference, respects rounded display precision, and refuses unsafe metric
    equivalence or annual/quarterly flow alignment.
    """
    unit = fincrux_report.get("unit_metadata") or {"status": "UNKNOWN_OR_UNSUPPORTED"}
    if dalal_report.get("stale") is not False:
        freshness_unknown = dalal_report.get("stale") is not True
        skip_status = (
            "SKIPPED_DALALOS_FRESHNESS_UNKNOWN"
            if freshness_unknown else "SKIPPED_STALE_DALALOS_SOURCE"
        )
        skip_reason = (
            "DalalOS did not explicitly confirm freshness; numeric comparison and unit inference are blocked."
            if freshness_unknown else
            "DalalOS explicitly flagged the financial response as stale; numeric comparison and unit inference are blocked."
        )
        return {
            "unit_metadata": unit,
            "comparison_count": 0,
            "comparisons": [],
            "non_comparable_metrics": [{
                "metric": "all_numeric_comparisons",
                "status": skip_status,
                "reason": skip_reason,
            }],
            "overall_status": skip_status,
        }
    if unit.get("status") != "RESOLVED":
        inferred = _infer_fincrux_unit_from_dalalos(dalal_report, fincrux_report)
        if inferred.get("status") == "INFERRED_BY_CROSS_PROVIDER":
            unit = inferred

    dalal_periods = {
        row.get("period_end"): row
        for row in dalal_report.get("period_values", [])
        if isinstance(row, dict) and row.get("period_end")
    }
    # Balance-sheet values are point-in-time amounts. Prefer the provider's
    # explicit balance_sheet_as_of date; only fall back to period_end when it
    # was not supplied, and never align a balance sheet by an income period
    # when the two dates differ.
    dalal_balance_periods = {}
    for row in dalal_report.get("period_values", []):
        if not isinstance(row, dict):
            continue
        balance_period = row.get("balance_sheet_as_of") or row.get("period_end")
        if balance_period:
            dalal_balance_periods[balance_period] = row
    fincrux_sections = fincrux_report.get("section_matrix_metric_records") or {}
    quarterly_records = fincrux_sections.get("quarterly_results", [])
    balance_records = fincrux_sections.get("balance_sheet", [])
    results: list[dict] = []

    metric_specs = {
        "sales": {
            "labels": {"sales", "revenue", "revenue from operations"},
            "dalal_section": "income", "dalal_field": "revenue_from_operations",
            "section": "quarterly_results",
            "definition_status": "MAPPED_REVENUE_FROM_OPERATIONS",
        },
        "interest": {
            "labels": {"interest"},
            "dalal_section": "income", "dalal_field": "interest_expense",
            "section": "quarterly_results",
            "definition_status": "MAPPED_INTEREST_EXPENSE",
        },
        "depreciation": {
            "labels": {"depreciation"},
            "dalal_section": "income", "dalal_field": "depreciation",
            "section": "quarterly_results",
            "definition_status": "MAPPED_DEPRECIATION",
        },
        "profit_before_tax": {
            "labels": {"profit before tax", "profit before taxation", "pbt"},
            "dalal_section": "income", "dalal_field": "pretax_income_after_associates",
            "section": "quarterly_results",
            "definition_status": "MAPPED_PBT_AFTER_ASSOCIATES",
        },
        "net_profit": {
            "labels": {"net profit", "net profit after tax", "profit after tax"},
            "dalal_section": "income", "dalal_field": "net_income",
            "section": "quarterly_results",
            "definition_status": "REVIEW_GROUP_NET_INCOME_VS_OWNERS_ONLY",
        },
        "total_assets": {
            "labels": {"total assets"},
            "dalal_section": "balance_sheet", "dalal_field": "total_assets",
            "section": "balance_sheet",
            "definition_status": "MAPPED_POINT_IN_TIME_TOTAL_ASSETS",
        },
        "borrowings": {
            "labels": {"borrowings", "total borrowings"},
            "dalal_section": "balance_sheet", "dalal_field": "total_debt",
            "section": "balance_sheet",
            "definition_status": "REVIEW_BORROWINGS_VS_TOTAL_DEBT",
        },
    }

    if unit.get("status") not in {"RESOLVED", "INFERRED_BY_CROSS_PROVIDER"}:
        for metric_name in metric_specs:
            results.append({
                "metric": metric_name,
                "status": "NOT_COMPARABLE_UNIT_UNKNOWN",
                "unit_metadata": unit,
            })
    else:
        for metric_name, spec in metric_specs.items():
            if (
                spec["section"] == "balance_sheet"
                and unit.get("status") == "INFERRED_BY_CROSS_PROVIDER"
            ):
                results.append({
                    "metric": metric_name,
                    "status": "NOT_COMPARABLE_SECTION_SCALE_UNVERIFIED",
                    "reason": (
                        "The scale was inferred from quarterly income-statement anchors. "
                        "Fincrux did not declare or independently corroborate the balance-sheet section's unit."
                    ),
                    "fincrux_section": "balance_sheet",
                })
                continue
            records = quarterly_records if spec["section"] == "quarterly_results" else balance_records
            target_periods = dalal_balance_periods if spec["section"] == "balance_sheet" else dalal_periods
            candidates = [
                row for row in records
                if str(row.get("metric", "")).strip().casefold() in spec["labels"]
                and row.get("period") in target_periods
            ]
            if not candidates:
                results.append({
                    "metric": metric_name,
                    "status": "NO_COMMON_PERIOD_OR_METRIC_NOT_FOUND",
                    "fincrux_section": spec["section"],
                })
                continue
            for row in candidates:
                period = row.get("period")
                dalal = target_periods.get(period) or {}
                dalal_block = dalal.get(spec["dalal_section"])
                dalal_block = dalal_block if isinstance(dalal_block, dict) else {}
                dalal_value = dalal_block.get(spec["dalal_field"])
                if isinstance(dalal_value, bool) or not isinstance(dalal_value, (int, float)):
                    results.append({
                        "metric": metric_name, "period": period,
                        "fincrux_value": row.get("value"), "dalalos_value": dalal_value,
                        "status": "DALALOS_VALUE_UNAVAILABLE",
                        "fincrux_section": spec["section"],
                    })
                    continue

                fincrux_inr = row["value"] * unit["to_inr_multiplier"]
                difference = fincrux_inr - dalal_value
                percent_difference = (difference / dalal_value) * 100 if dalal_value != 0 else None
                # Integer table entries are displayed at whole-unit precision;
                # tolerate half of the display unit, not an arbitrary percentage.
                rounding_tolerance = (
                    unit["to_inr_multiplier"] / 2
                    if isinstance(row.get("value"), int) and not isinstance(row.get("value"), bool)
                    else 0
                )
                if difference == 0:
                    numeric_status = "NUMERIC_EQUAL"
                elif abs(difference) <= rounding_tolerance:
                    numeric_status = "NUMERIC_MATCH_WITHIN_ROUNDING"
                else:
                    numeric_status = "NUMERIC_DIFFERENCE_REVIEW"

                status = numeric_status
                if spec["definition_status"] in {
                    "REVIEW_BORROWINGS_VS_TOTAL_DEBT",
                    "REVIEW_GROUP_NET_INCOME_VS_OWNERS_ONLY",
                }:
                    status = (
                        "DEFINITION_REVIEW_WITH_NUMERIC_VARIANCE"
                        if numeric_status == "NUMERIC_DIFFERENCE_REVIEW"
                        else "DEFINITION_REVIEW_WITH_NUMERIC_MATCH"
                    )
                results.append({
                    "metric": metric_name,
                    "period": period,
                    "fincrux_value_raw": row.get("value"),
                    "fincrux_raw_unit": unit,
                    "fincrux_value_in_inr": fincrux_inr,
                    "dalalos_value_in_inr": dalal_value,
                    "difference_in_inr": difference,
                    "percent_difference_vs_dalalos": percent_difference,
                    "rounding_tolerance_in_inr": rounding_tolerance,
                    "status": status,
                    "numeric_status": numeric_status,
                    "definition_status": spec["definition_status"],
                    "fincrux_section": spec["section"],
                })

    # These displayed items must not be force-mapped to similarly named
    # DalalOS fields until the underlying definitions and period bases match.
    skipped = [
        {
            "metric": "expenses",
            "status": "NOT_COMPARABLE_DEFINITION",
            "reason": "Fincrux's simplified quarterly 'Expenses' line does not match DalalOS total_expenses for the live consolidated sample; it is excluded rather than producing a false discrepancy.",
        },
        {
            "metric": "operating_profit",
            "status": "NOT_COMPARABLE_DEFINITION",
            "reason": "Fincrux 'Operating Profit' does not consistently equal DalalOS EBITDA excluding other income (including a material associate-income difference in one quarter).",
        },
        {
            "metric": "other_income",
            "status": "NOT_COMPARABLE_DEFINITION",
            "reason": "Fincrux simplified 'Other Income' does not consistently map to DalalOS other_income across the four live periods.",
        },
        {
            "metric": "total_liabilities",
            "status": "NOT_COMPARABLE_DEFINITION",
            "reason": "Fincrux 'Total Liabilities' equals total assets and includes equity; DalalOS total_liabilities is liabilities-only.",
        },
        {
            "metric": "cash_flows",
            "status": "NOT_AVAILABLE_IN_DALALOS_QUARTERLY_RESPONSE",
            "reason": "Fincrux cash-flow section is annual (March period ends); the DalalOS quarterly response does not provide a cash-flow block. No annual-vs-quarterly alignment is attempted.",
        },
        {
            "metric": "profit_and_loss_section",
            "status": "CADENCE_NOT_CONFIRMED",
            "reason": "Fincrux profit_and_loss is annual in the live sample; coincident March period-end does not prove comparable duration to a quarterly flow.",
        },
    ]
    comparable = [row for row in results if row.get("status") in {
        "NUMERIC_EQUAL", "NUMERIC_MATCH_WITHIN_ROUNDING", "NUMERIC_DIFFERENCE_REVIEW",
        "DEFINITION_REVIEW_WITH_NUMERIC_VARIANCE", "DEFINITION_REVIEW_WITH_NUMERIC_MATCH",
    }]
    return {
        "unit_metadata": unit,
        "comparison_count": len(comparable),
        "comparisons": results,
        "non_comparable_metrics": skipped,
        "overall_status": "COMPARISONS_AVAILABLE" if comparable else "NO_SAFE_NUMERIC_COMPARISONS",
        "policy": "Provider-declared units are preferred. If absent, INR crore is inferred only from at least 12 same-period values across at least 4 metrics and 3 periods, each within 0.1% of DalalOS INR figures. Integer display values receive a half-unit rounding tolerance. Definition and cadence mismatches remain review-only or non-comparable; no automatic provider data are rewritten.",
    }

def _request_json(provider: str, url: str, *, headers: dict | None = None,
                  params: dict | None = None,
                  response_meta: dict | None = None) -> tuple[int | None, dict | None, dict | None]:
    """Perform exactly one request; never retry or print request URLs/credentials."""
    try:
        response = requests.get(
            url, headers=headers or {}, params=params or {},
            timeout=TIMEOUT_SECONDS, allow_redirects=False,
        )
    except requests.RequestException as exc:
        return None, None, {
            "provider": provider, "status": "NETWORK_ERROR",
            "error_type": type(exc).__name__, "retry_performed": False,
        }
    try:
        status_code = int(response.status_code)
        if response_meta is not None:
            response_headers = getattr(response, "headers", {}) or {}
            charged = response_headers.get("X-DalalOS-Credits-Charged")
            if charged is not None and str(charged).strip().isdigit():
                response_meta["dalalos_credits_charged"] = int(str(charged).strip())
            remaining = response_headers.get("X-DalalOS-Credits-Remaining")
            if remaining is not None and str(remaining).strip().isdigit():
                response_meta["dalalos_credits_remaining"] = int(str(remaining).strip())
        if status_code != 200:
            return status_code, None, _http_failure(provider, status_code)
        try:
            payload = response.json()
        except ValueError:
            return status_code, None, {
                "provider": provider, "status": "INVALID_JSON",
                "retry_performed": False,
            }
        if not isinstance(payload, dict):
            return status_code, None, {
                "provider": provider, "status": "INVALID_RESPONSE",
                "reason": "JSON root is not an object",
            }
        return status_code, payload, None
    finally:
        response.close()


def _governed_request(
    ledger: ProviderQuotaLedger,
    provider: str,
    url: str,
    *,
    endpoint: str,
    cache_params: dict,
    headers: dict | None = None,
    params: dict | None = None,
    ttl_seconds: int = 6 * 60 * 60,
    priority: bool = False,
) -> tuple[int | None, dict | None, dict | None, dict]:
    """Use a fresh cache entry when available; otherwise reserve quota and call once."""
    cache_key = ledger.cache_key(provider, endpoint, cache_params)
    cached = ledger.cache_get(cache_key)
    if cached is not None:
        return 200, cached, None, {"cache_hit": True, "quota_reserved": 0}
    try:
        window = ledger.reserve(provider, 1, priority=priority)
    except QuotaExceeded:
        return None, None, {
            "provider": provider, "status": "SKIPPED_QUOTA_EXHAUSTED",
            "retry_performed": False,
        }, {"cache_hit": False, "quota_reserved": 0}
    except CircuitOpen:
        return None, None, {
            "provider": provider, "status": "SKIPPED_CIRCUIT_OPEN",
            "retry_performed": False,
        }, {"cache_hit": False, "quota_reserved": 0}

    meta: dict = {"cache_hit": False, "quota_reserved": 1}
    status, payload, error = _request_json(
        provider, url, headers=headers, params=params, response_meta=meta
    )
    if status is not None:
        ledger.record_http_outcome(provider, status)
    actual_charge = meta.get("dalalos_credits_charged") if provider == "dalalos" else None
    if actual_charge is not None:
        ledger.reconcile_charge(provider, window, 1, actual_charge)
    api_success = bool(
        isinstance(payload, dict)
        and (payload.get("status") == "success"
             or str(payload.get("success", "")).lower() in {"true", "1"})
    )
    if status == 200 and api_success:
        ledger.cache_set(cache_key, provider, payload, ttl_seconds)
    return status, payload, error, meta


def run(symbol: str = "ADANIPORTS", expected_basis: str = "consolidated") -> dict:
    symbol = str(symbol or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9&._-]{1,30}", symbol):
        raise ValueError("Invalid NSE trading symbol; allowed characters are A-Z, 0-9, &, period, underscore and hyphen")
    if not isinstance(expected_basis, str):
        raise ValueError("statement basis must be consolidated or standalone")
    expected_basis = expected_basis.strip().lower()
    if expected_basis not in {"consolidated", "standalone"}:
        raise ValueError("statement basis must be consolidated or standalone")

    report: dict[str, Any] = {
        "run_date_utc": date.today().isoformat(),
        "symbol": symbol,
        "expected_statement_basis": expected_basis.lower(),
        "production_changes": False,
        "retry_policy": "one request per provider; no automatic retries; HTTP 429 is not retried",
        "providers": {},
    }

    ledger_path = os.getenv("PROVIDER_LEDGER_PATH", ".stock_intel_provider_quota.sqlite3")
    ledger = ProviderQuotaLedger(ledger_path)
    priority_request = os.getenv("PROVIDER_PRIORITY_REQUEST", "false").strip().lower() in {"1", "true", "yes"}
    report["priority_request"] = priority_request

    dalal_key = os.getenv("DALAL_API_KEY", "").strip()
    if not dalal_key:
        report["providers"]["dalalos"] = {"provider": "DalalOS", "status": "SKIPPED_MISSING_SECRET"}
    else:
        status, payload, error, meta = _governed_request(
            ledger, "dalalos",
            f"{DALALOS_BASE}/stocks/{symbol}/financials",
            endpoint=f"/stocks/{symbol}/financials",
            cache_params={"period_type": "quarterly", "limit": 4,
                          "statement_type": expected_basis.lower()},
            priority=priority_request,
            headers={"Authorization": f"Bearer {dalal_key}", "Accept": "application/json",
                     "User-Agent": USER_AGENT},
            params={"period_type": "quarterly", "limit": 4,
                    "statement_type": expected_basis.lower()},
        )
        report["providers"]["dalalos"] = error or validate_dalalos_payload(payload or {}, symbol, expected_basis)
        report["providers"]["dalalos"]["http_status"] = status
        report["providers"]["dalalos"]["cache_hit"] = meta.get("cache_hit", False)
        report["providers"]["dalalos"]["quota_reserved"] = meta.get("quota_reserved", 0)
        for field in ("dalalos_credits_charged", "dalalos_credits_remaining"):
            if field in meta:
                report["providers"]["dalalos"][field] = meta[field]

    fincrux_key = os.getenv("FINCRUX_API_KEY", "").strip()
    if not fincrux_key:
        report["providers"]["fincrux"] = {"provider": "Fincrux", "status": "SKIPPED_MISSING_SECRET"}
    else:
        status, payload, error, meta = _governed_request(
            ledger, "fincrux",
            f"{FINCRUX_BASE}/api/financials/{symbol}",
            endpoint=f"/api/financials/{symbol}",
            cache_params={"statement_type": expected_basis.lower()},
            priority=priority_request,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            params={"api_key": fincrux_key, "statement_type": expected_basis.lower()},
        )
        report["providers"]["fincrux"] = error or validate_fincrux_payload(payload or {}, symbol, expected_basis)
        report["providers"]["fincrux"]["http_status"] = status
        report["providers"]["fincrux"]["cache_hit"] = meta.get("cache_hit", False)
        report["providers"]["fincrux"]["quota_reserved"] = meta.get("quota_reserved", 0)

    dalal_periods = set(report["providers"]["dalalos"].get("period_ends", []))
    fincrux_period_sections = report["providers"]["fincrux"].get("section_periods", {})
    # Only explicitly quarterly Fincrux sections participate in quarterly alignment.
    quarterly_section_names = ("quarterly_results", "shareholding_quarterly")
    other_financial_section_names = ("profit_and_loss", "balance_sheet", "cash_flows", "ratios")
    fincrux_quarterly_periods: set[str] = set()
    for section_name in quarterly_section_names:
        fincrux_quarterly_periods.update(
            period for period in fincrux_period_sections.get(section_name, [])
            if _is_quarter_end_period(period)
        )
    fincrux_other_section_periods = {
        name: sorted(set(fincrux_period_sections.get(name, [])))
        for name in other_financial_section_names
    }
    fincrux_annual_shareholding_periods = set(
        fincrux_period_sections.get("shareholding_yearly", [])
    )
    report["period_alignment"] = {
        "period_basis": "quarterly_results_and_quarterly_shareholding_only",
        "dalalos_periods": sorted(dalal_periods),
        "fincrux_quarterly_periods": sorted(fincrux_quarterly_periods),
        "fincrux_other_section_periods": fincrux_other_section_periods,
        "fincrux_annual_shareholding_periods": sorted(fincrux_annual_shareholding_periods),
        "overlap": sorted(dalal_periods & fincrux_quarterly_periods),
        "dalalos_only": sorted(dalal_periods - fincrux_quarterly_periods),
        "fincrux_only": sorted(fincrux_quarterly_periods - dalal_periods),
        "note": "Quarterly alignment uses only quarterly_results and quarterly shareholding. P&L, balance sheet, cash flows and ratios are reported separately until their cadence is confirmed; annual shareholding is separate. Numeric values are not compared until exact line items, units, currency, and reporting bases are independently mapped.",
    }

    statuses = [item.get("status") for item in report["providers"].values()]
    dalal_report = report["providers"].get("dalalos", {})
    fincrux_report = report["providers"].get("fincrux", {})
    if (
        dalal_report.get("provider") == "DalalOS"
        and fincrux_report.get("provider") == "Fincrux"
        and dalal_report.get("status") == "PASS"
        and fincrux_report.get("status") == "PASS"
    ):
        report["numeric_reconciliation"] = reconcile_financial_values(
            dalal_report, fincrux_report
        )
    else:
        report["numeric_reconciliation"] = {
            "overall_status": "SKIPPED_PROVIDER_VALIDATION_NOT_PASSED",
            "comparisons": [],
        }
    report["status"] = "PASS" if statuses and all(value == "PASS" for value in statuses) else "PARTIAL_OR_FAILED"
    return report


if __name__ == "__main__":
    symbol = os.getenv("TEST_SYMBOL", "ADANIPORTS")
    basis = os.getenv("TEST_STATEMENT_BASIS", "consolidated")
    report = run(symbol, basis)
    output_path = Path(os.getenv("REPORT_PATH", "fundamentals-api-report.json"))
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    sys.exit(0 if report["status"] == "PASS" else 1)
