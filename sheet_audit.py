"""Pure helpers for a comprehensive, strictly read-only Google Sheets audit."""
from collections import Counter
import re

REQUIRED_TABS = (
    "Watchlist", "MainWatchlist", "Volume_History", "Stock_Intelligence",
    "Alert_Log", "Telegram_Log", "Daily_Batch_Log", "News_History",
    "Financial_Sources", "Financial_Data",
)


def normalise(value):
    return "".join(ch for ch in str(value or "").strip().lower() if ch.isalnum())


def rows_to_records(values):
    if not values:
        return [], []
    headers = [str(value or "").strip() for value in values[0]]
    records = []
    for row_number, row in enumerate(values[1:], start=2):
        if not any(str(value or "").strip() for value in row):
            continue
        record = {}
        for index in range(max(len(headers), len(row))):
            key = headers[index] if index < len(headers) and headers[index] else f"column_{index + 1}"
            if key in record:
                key = f"column_{index + 1}"
            record[key] = row[index] if index < len(row) else ""
        record["_sheet_row"] = row_number
        records.append(record)
    return headers, records


def find_key(record, *aliases):
    wanted = {normalise(alias) for alias in aliases}
    return next((key for key in record if normalise(key) in wanted), None)


def value(record, *aliases):
    key = find_key(record, *aliases)
    return record.get(key, "") if key else ""


def extract_stock_code_from_message(message):
    """Extract Code from Telegram text with real or escaped newlines."""
    text = str(message or "").replace(chr(92) + "n", "\n")
    for line in text.splitlines():
        match = re.match(r"^\s*Code:\s*(.+?)\s*$", line, re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return ""

def tab_summary(tab_name, headers, records):
    result = {"row_count_excluding_header": len(records), "headers": headers}
    if records:
        for field, aliases in {
            "status_counts": ("status", "alertStatus", "action"),
            "run_mode_counts": ("run_mode", "runMode"),
            "alert_level_counts": ("alertLevel", "level", "threshold"),
        }.items():
            key = find_key(records[0], *aliases)
            if key:
                counts = Counter(str(row.get(key, "")).strip() for row in records
                                 if str(row.get(key, "")).strip())
                result[field] = dict(sorted(counts.items()))

    if tab_name in ("Watchlist", "MainWatchlist"):
        code_key = find_key(records[0], "CODE", "Stock Code", "Symbol") if records else None
        if code_key:
            codes = [str(row.get(code_key, "")).strip().upper() for row in records]
            result["blank_code_rows"] = sum(not code for code in codes)
            result["blank_code_row_details"] = [
                {"sheet_row": row["_sheet_row"], "values": {
                    key: row.get(key, "") for key in headers
                }}
                for row, code in zip(records, codes) if not code
            ]
            nonblank = [code for code in codes if code]
            result["duplicate_code_count"] = len(nonblank) - len(set(nonblank))
            result["unique_stock_codes"] = len(set(nonblank))

    if tab_name == "Daily_Batch_Log":
        error_status_records = []
        diagnostic_records = []
        for row in records:
            status = str(value(row, "status")).strip().upper()
            error_text = str(value(row, "error", "errorMessage", "failureReason")).strip()
            detail = {
                "sheet_row": row["_sheet_row"],
                "run_date": value(row, "runDate", "date"),
                "stock_code": value(row, "stockCode", "code"),
                "stock_name": value(row, "stockName", "name"),
                "status": status,
                "priority": value(row, "priority"),
                "error": error_text,
            }
            if status == "ERROR":
                error_status_records.append(detail)
            elif error_text:
                diagnostic_records.append(detail)
        result["error_record_count"] = len(error_status_records)
        result["error_records"] = error_status_records
        result["nonterminal_error_text_count"] = len(diagnostic_records)
        result["nonterminal_error_text_records"] = diagnostic_records
        recoveries = []
        for error in error_status_records:
            later = [
                row for row in records
                if str(value(row, "stockCode", "code")).strip() == str(error["stock_code"]).strip()
                and str(value(row, "runDate", "date"))[:10] > str(error["run_date"])[:10]
            ]
            later.sort(key=lambda row: str(value(row, "runDate", "date")))
            recoveries.append({
                "error_sheet_row": error["sheet_row"],
                "stock_code": error["stock_code"],
                "error_date": error["run_date"],
                "later_record_count": len(later),
                "latest_later_record": ({
                    "sheet_row": later[-1]["_sheet_row"],
                    "run_date": value(later[-1], "runDate", "date"),
                    "status": value(later[-1], "status"),
                    "error": value(later[-1], "error", "errorMessage", "failureReason"),
                } if later else None),
            })
        result["error_recovery_checks"] = recoveries
        result["latest_run_date"] = max(
            (str(value(row, "runDate", "date"))[:10] for row in records),
            default="",
        )

    if tab_name == "Telegram_Log":
        result["send_count"] = sum(
            str(value(row, "action")).strip().upper() == "SEND" for row in records
        )
        result["edit_count"] = sum(
            str(value(row, "action")).strip().upper() == "EDIT" for row in records
        )
        result["send_records"] = [
            {
                "sheet_row": row["_sheet_row"],
                "timestamp_ist": value(row, "timestamp_ist", "timestamp"),
                "message_id": value(row, "message_id"),
                "run_id": value(row, "run_id"),
                "run_mode": value(row, "run_mode"),
                "stock_code": (re.search(r"(?im)^Code:\s*(.+)$", str(value(row, "message_text", "message"))) or [None, ""])[1].strip(),
                "message_text": str(value(row, "message_text", "message"))[:1200],
            }
            for row in records
            if str(value(row, "action")).strip().upper() == "SEND"
        ]

    if tab_name == "Alert_Log":
        result["alert_records"] = [
            {
                "sheet_row": row["_sheet_row"],
                "date": value(row, "date", "timestamp"),
                "stock": value(row, "stock", "stockCode", "symbol"),
                "level": value(row, "alertLevel", "level", "threshold", "Alert_Log"),
                "price_change": value(row, "priceChange", "change"),
            }
            for row in records
        ]
    return result


def build_report(tab_values, generated_at_utc, spreadsheet_id_suffix, formula_values=None):
    report = {
        "generated_at_utc": generated_at_utc,
        "spreadsheet_id_suffix": spreadsheet_id_suffix,
        "read_only": True,
        "tabs": {},
        "missing_tabs": [],
        "cross_checks": {},
    }
    for tab_name in REQUIRED_TABS:
        if tab_name not in tab_values:
            report["missing_tabs"].append(tab_name)
            report["tabs"][tab_name] = {"error": "Worksheet not found"}
            continue
        headers, records = rows_to_records(tab_values[tab_name])
        report["tabs"][tab_name] = tab_summary(tab_name, headers, records)
        if tab_name in ("Watchlist", "MainWatchlist"):
            report["tabs"][tab_name]["first_rows_values"] = tab_values[tab_name][:8]
            if formula_values and tab_name in formula_values:
                report["tabs"][tab_name]["first_rows_formulas"] = formula_values[tab_name]

    daily = report["tabs"]["Daily_Batch_Log"]
    telegram = report["tabs"]["Telegram_Log"]
    alert_log = report["tabs"]["Alert_Log"]
    if "Daily_Batch_Log" in tab_values and "Telegram_Log" in tab_values:
        _, daily_records = rows_to_records(tab_values["Daily_Batch_Log"])
        _, telegram_records = rows_to_records(tab_values["Telegram_Log"])
        reconciliation = []
        for sent in telegram_records:
            if str(value(sent, "action")).strip().upper() != "SEND":
                continue
            code = (re.search(r"(?im)^Code:\s*(.+)$", str(value(sent, "message_text", "message"))) or [None, ""])[1].strip()
            sent_date = str(value(sent, "timestamp_ist", "timestamp"))[:10]
            candidates = [
                row for row in daily_records
                if str(value(row, "stockCode", "code")).strip().upper() == code.upper()
                and str(value(row, "runDate", "date"))[:10] == sent_date
            ]
            reconciliation.append({
                "telegram_sheet_row": sent["_sheet_row"],
                "timestamp_ist": value(sent, "timestamp_ist", "timestamp"),
                "run_id": value(sent, "run_id"),
                "stock_code": code,
                "same_date_daily_batch_matches": len(candidates),
                "daily_batch_records": [
                    {
                        "sheet_row": row["_sheet_row"],
                        "status": value(row, "status"),
                        "weekly_change": value(row, "weeklyChange", "weeklyChangePct", "weeklyPctChange"),
                        "priority": value(row, "priority"),
                        "telegram_sent_at": value(row, "telegramSentAt"),
                        "error": value(row, "error"),
                    }
                    for row in candidates
                ],
                "reconciliation_status": (
                    "MATCHED_BY_STOCK_AND_DATE" if candidates
                    else "NO_MATCH_IN_AVAILABLE_DAILY_BATCH_LOG"
                ),
            })
        report["telegram_reconciliation"] = {
            "method": "stock code + calendar date; run_id is not present in Daily_Batch_Log",
            "records": reconciliation,
            "matched_count": sum(x["same_date_daily_batch_matches"] > 0 for x in reconciliation),
            "unmatched_count": sum(x["same_date_daily_batch_matches"] == 0 for x in reconciliation),
            "limitation": "A same-date match is not proof of causation; absence of a match may reflect incomplete historical logging.",
        }

    report["cross_checks"] = {
        "daily_batch_error_records": daily.get("error_record_count"),
        "telegram_confirmed_sends": telegram.get("send_count"),
        "telegram_edits": telegram.get("edit_count"),
        "alert_log_records": alert_log.get("row_count_excluding_header"),
        "telegram_log_available": "error" not in telegram,
        "alert_log_available": "error" not in alert_log,
    }
    return report
