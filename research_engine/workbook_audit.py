"""Audit every MainWatchlist code against local official NSE/BSE EOD files.

The workbook and exchange files stay on the operator's machine. This tool
produces an audit only; it does not modify the workbook or call Google Sheets.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from openpyxl import load_workbook

from .identifiers import parse_watchlist_code
from .market_data import parse_bhavcopy_csv, parse_bhavcopy_zip


NSE_SME_SERIES = {"SM", "ST"}
NSE_COMMON_EQUITY_SERIES = {"EQ", "BE", "BZ", "BL", "E1", "E2"}


def load_watchlist_xlsx(path: str | Path, sheet_name: str = "MainWatchlist") -> list[dict]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet_name not in workbook.sheetnames:
            raise ValueError(f"Workbook does not contain sheet {sheet_name!r}")
        sheet = workbook[sheet_name]
        header_row_index = None
        headers = []
        for index, row in enumerate(sheet.iter_rows(min_row=1, max_row=20, values_only=True), start=1):
            current = [str(value or "").strip() for value in row]
            if "CODE" in current:
                header_row_index, headers = index, current
                break
        if header_row_index is None:
            raise ValueError("Could not find a header row containing CODE")
        code_index = headers.index("CODE")
        records = []
        for row_number, values in enumerate(
            sheet.iter_rows(min_row=header_row_index + 1, values_only=True),
            start=header_row_index + 1,
        ):
            values = list(values)
            # Excel's used range can extend hundreds of empty formatted rows.
            # Ignore fully empty rows, but retain a genuinely populated row
            # whose CODE cell is blank so the audit can flag it.
            if not any(value not in (None, "") for value in values):
                continue
            record = {
                headers[i]: values[i] if i < len(values) else None
                for i in range(len(headers)) if headers[i]
            }
            if code_index >= len(values) or values[code_index] in (None, ""):
                record["CODE"] = ""
            record["_row_number"] = row_number
            records.append(record)
        return records
    finally:
        workbook.close()


def audit_watchlist_metadata(watchlist_rows: list[dict]) -> dict:
    """Flag missing identity/classification metadata without guessing replacements."""
    issues = []
    counts = {
        "rows_seen": len(watchlist_rows or []),
        "blank_code": 0,
        "index_rows": 0,
        "etf_rows": 0,
        "company_rows": 0,
        "missing_company": 0,
        "missing_aliases": 0,
        "missing_sector": 0,
        "missing_industry": 0,
        "unclassified_sector_or_industry": 0,
    }
    for row in watchlist_rows or []:
        code = str(row.get("CODE") or "").strip().upper()
        if not code:
            counts["blank_code"] += 1
            issues.append({"row": row.get("_row_number"), "code": "", "issues": ["blank_code"]})
            continue
        sector = str(row.get("Sector") or row.get("sector") or "").strip()
        industry = str(row.get("Industry") or row.get("industry") or "").strip()
        stock = str(row.get("STOCK") or row.get("stock") or "").strip()
        company = str(row.get("COMPANY") or row.get("company") or "").strip()
        aliases = row.get("ALIASES", row.get("aliases", [])) or []
        if isinstance(aliases, str):
            aliases = [item.strip() for item in aliases.split(",") if item.strip()]
        row_issues = []
        if code.startswith("INDEX"):
            counts["index_rows"] += 1
            continue
        if sector.upper().startswith("ETF") or " ETF" in stock.upper():
            counts["etf_rows"] += 1
            continue
        counts["company_rows"] += 1
        if not company:
            counts["missing_company"] += 1
            row_issues.append("missing_company")
        if not aliases:
            counts["missing_aliases"] += 1
            row_issues.append("missing_aliases")
        if not sector:
            counts["missing_sector"] += 1
            row_issues.append("missing_sector")
        if not industry:
            counts["missing_industry"] += 1
            row_issues.append("missing_industry")
        if "unclassified" in f"{sector} {industry}".lower():
            counts["unclassified_sector_or_industry"] += 1
            row_issues.append("unclassified_sector_or_industry")
        if row_issues:
            issues.append({
                "row": row.get("_row_number"), "code": code,
                "company": company or stock, "issues": row_issues,
            })
    return {
        "status": "INCOMPLETE" if issues else "COMPLETE",
        "counts": counts,
        "issues": issues,
        "note": "This is a completeness audit only; it does not certify sector/industry values against an exchange taxonomy.",
    }


def _records_for_security(records: list[dict], key) -> list[dict]:
    candidates = []
    for record in records:
        if record.get("exchange") != key.exchange:
            continue
        if key.exchange == "BSE":
            code = str(record.get("scrip_code") or "").strip().lstrip("0")
            if code and code == key.symbol_or_code.lstrip("0"):
                candidates.append(record)
            continue
        if str(record.get("symbol") or "").upper() != key.symbol_or_code:
            continue
        series = str(record.get("series") or "").upper()
        if key.segment == "SME":
            if series in NSE_SME_SERIES:
                candidates.append(record)
        elif series in NSE_COMMON_EQUITY_SERIES:
            candidates.append(record)
    return candidates


def audit_watchlist_eod(watchlist_rows: list[dict], eod_records: list[dict]) -> dict:
    """Match all codes against exchange-native symbol/code and series."""
    seen = set()
    statuses = {"matched": [], "missing": [], "ambiguous": [], "invalid": [], "blank": [], "duplicate": []}
    for row in watchlist_rows or []:
        row_number = row.get("_row_number")
        code = str(row.get("CODE") or "").strip().upper()
        if not code:
            statuses["blank"].append({"row": row_number})
            continue
        if code in seen:
            statuses["duplicate"].append({"row": row_number, "code": code})
            continue
        seen.add(code)
        try:
            key = parse_watchlist_code(code)
        except ValueError as exc:
            statuses["invalid"].append({"row": row_number, "code": code, "reason": str(exc)})
            continue
        matches = _records_for_security(eod_records, key)
        if len(matches) == 1:
            record = matches[0]
            statuses["matched"].append({
                "row": row_number, "code": code, "trade_date": (
                    record["trade_date"].isoformat() if record.get("trade_date") else None
                ),
                "symbol": record.get("symbol"),
                "scrip_code": record.get("scrip_code"),
                "series": record.get("series"),
                "isin": record.get("isin"),
                "close": record.get("close"),
                "volume": record.get("volume"),
                "delivery_qty": record.get("delivery_qty"),
                "delivery_pct": record.get("delivery_pct"),
                "source": record.get("source"),
            })
        elif not matches:
            statuses["missing"].append({"row": row_number, "code": code, "expected_segment": key.segment})
        else:
            statuses["ambiguous"].append({
                "row": row_number, "code": code,
                "candidates": [{
                    "series": item.get("series"), "isin": item.get("isin"),
                    "symbol": item.get("symbol"), "scrip_code": item.get("scrip_code"),
                    "trade_date": item.get("trade_date").isoformat() if item.get("trade_date") else None,
                } for item in matches],
            })
    unique_count = sum(len(statuses[k]) for k in ("matched", "missing", "ambiguous", "invalid"))
    matched = len(statuses["matched"])
    trade_dates = sorted({
        item["trade_date"] for item in statuses["matched"] if item.get("trade_date")
    })
    mixed_trade_dates = len(trade_dates) > 1
    incomplete = any(statuses[k] for k in ("missing", "ambiguous", "invalid", "duplicate")) or mixed_trade_dates
    trade_dates = sorted({
        item["trade_date"] for item in statuses["matched"] if item.get("trade_date")
    })
    mixed_trade_dates = len(trade_dates) > 1
    return {
        "unique_security_count": len(seen),
        "rows_seen": len(watchlist_rows or []),
        "counts": {key: len(value) for key, value in statuses.items()},
        "coverage_pct": round(100 * matched / unique_count, 2) if unique_count else 0.0,
        "trade_dates": trade_dates,
        "mixed_trade_dates": mixed_trade_dates,
        "results": statuses,
        "status": "INCOMPLETE" if incomplete else "COMPLETE",
        "note": "BSE and NSE files must be combined for a mixed-exchange watchlist. Duplicate, unmatched, mixed-date or ambiguous records are never silently accepted.",
    }


def audit_workbook_metadata_file(workbook_path: str | Path,
                                sheet_name: str = "MainWatchlist") -> dict:
    """Run identity/classification completeness checks without requiring EOD files."""
    watchlist = load_watchlist_xlsx(workbook_path, sheet_name)
    return {
        "workbook": str(workbook_path),
        "sheet": sheet_name,
        "watchlist_metadata": audit_watchlist_metadata(watchlist),
    }


def audit_files(workbook_path: str | Path, *, nse_path: str | Path | None = None,
                bse_path: str | Path | None = None,
                sheet_name: str = "MainWatchlist") -> dict:
    watchlist = load_watchlist_xlsx(workbook_path, sheet_name)
    records = []
    if nse_path:
        data = Path(nse_path).read_bytes()
        if data[:2] == b"PK":
            records.extend(parse_bhavcopy_zip(data, "NSE", str(nse_path)))
        else:
            records.extend(parse_bhavcopy_csv(data, "NSE", str(nse_path)))
    if bse_path:
        records.extend(parse_bhavcopy_csv(Path(bse_path).read_bytes(), "BSE", str(bse_path)))
    if not records:
        raise ValueError("At least one dated NSE or BSE EOD file is required")
    result = audit_watchlist_eod(watchlist, records)
    result["watchlist_metadata"] = audit_watchlist_metadata(watchlist)
    result["workbook"] = str(workbook_path)
    result["sheet"] = sheet_name
    result["source_files"] = {
        "nse": str(nse_path) if nse_path else None,
        "bse": str(bse_path) if bse_path else None,
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", required=True)
    parser.add_argument("--sheet", default="MainWatchlist")
    parser.add_argument("--nse", help="Dated NSE UDiFF or SME CSV/ZIP file")
    parser.add_argument("--bse", help="Dated BSE bhavcopy CSV file")
    parser.add_argument("--metadata-only", action="store_true",
                        help="Audit workbook identity/classification completeness without EOD files")
    parser.add_argument("--output", default="market_coverage_audit.json")
    args = parser.parse_args()
    if args.metadata_only:
        result = audit_workbook_metadata_file(args.workbook, args.sheet)
        summary = {
            "watchlist_metadata_status": result["watchlist_metadata"]["status"],
            "watchlist_metadata_counts": result["watchlist_metadata"]["counts"],
            "issue_rows": len(result["watchlist_metadata"]["issues"]),
        }
    else:
        result = audit_files(args.workbook, nse_path=args.nse, bse_path=args.bse, sheet_name=args.sheet)
        summary = {
            "status": result["status"], "counts": result["counts"],
            "coverage_pct": result["coverage_pct"], "trade_dates": result["trade_dates"],
            "watchlist_metadata_status": result["watchlist_metadata"]["status"],
            "watchlist_metadata_counts": result["watchlist_metadata"]["counts"],
        }
    Path(args.output).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(json.dumps({**summary, "output": args.output}, indent=2))
    if result["status"] != "COMPLETE":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
