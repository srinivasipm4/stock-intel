"""Read-only audit of MainWatchlist batch outputs; never writes to Google Sheets."""
import json
import os
from datetime import datetime
from pathlib import Path

import gspread
from google.oauth2.service_account import Credentials

SHEET_ID = "1O6hiefoF3IlStKFJrC7RD827GsOC5asWbEht6Sw_SC8"
TARGET_CODE = "BOM:526081"
TABS = ("Daily_Batch_Log", "News_History", "Financial_Sources", "Financial_Data")


def connect():
    info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    credentials = Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"]
    )
    return gspread.authorize(credentials).open_by_key(SHEET_ID)


def normalise(value):
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def run():
    spreadsheet = connect()
    report = {
        "generated_at_utc": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "spreadsheet_id_suffix": SHEET_ID[-6:],
        "read_only": True,
        "tabs": {},
        "target_stock_code": TARGET_CODE,
    }
    for tab_name in TABS:
        try:
            worksheet = spreadsheet.worksheet(tab_name)
            values = worksheet.get_all_values()
            headers = values[0] if values else []
            records = worksheet.get_all_records() if len(values) > 1 else []
            entry = {
                "row_count_excluding_header": max(0, len(values) - 1),
                "headers": headers,
            }
            if tab_name == "Daily_Batch_Log":
                code_key = next((key for key in records[0] if normalise(key) == "stockcode"), None) if records else None
                date_key = next((key for key in records[0] if normalise(key) == "rundate"), None) if records else None
                status_key = next((key for key in records[0] if normalise(key) == "status"), None) if records else None
                matches = [row for row in records if code_key and str(row.get(code_key, "")).strip() == TARGET_CODE]
                entry["target_stock_history"] = [
                    {key: row.get(key, "") for key in records[0]
                     if normalise(key) in {"rundate", "stockcode", "stockname", "weeklychange", "priority", "status", "updatedat", "error"}}
                    for row in matches[-12:]
                ]
                entry["latest_run_date"] = max(
                    (str(row.get(date_key, "")) for row in records if date_key),
                    default=""
                )
                entry["status_counts"] = {}
                for row in records:
                    status = str(row.get(status_key, "")).strip() if status_key else ""
                    if status:
                        entry["status_counts"][status] = entry["status_counts"].get(status, 0) + 1
            report["tabs"][tab_name] = entry
        except Exception as error:
            report["tabs"][tab_name] = {"error": str(error)}
    Path("mainwatchlist-sheet-audit.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    run()
