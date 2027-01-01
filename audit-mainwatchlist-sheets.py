"""Comprehensive read-only audit of all stock-intelligence production tabs."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import gspread
from google.oauth2.service_account import Credentials

from sheet_audit import REQUIRED_TABS, build_report

SHEET_ID = os.getenv(
    "GOOGLE_SHEET_ID",
    "1O6hiefoF3IlStKFJrC7RD827GsOC5asWbEht6Sw_SC8",
)


def connect():
    info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    credentials = Credentials.from_service_account_info(
        info,
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
    )
    return gspread.authorize(credentials).open_by_key(SHEET_ID)


def run():
    spreadsheet = connect()
    tab_values = {}
    formula_values = {}
    for tab_name in REQUIRED_TABS:
        try:
            worksheet = spreadsheet.worksheet(tab_name)
            tab_values[tab_name] = worksheet.get_all_values()
            if tab_name in ("Watchlist", "MainWatchlist"):
                formula_values[tab_name] = worksheet.get_all_values(
                    value_render_option="FORMULA"
                )[:8]
        except gspread.exceptions.WorksheetNotFound:
            continue

    report = build_report(
        tab_values,
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
        SHEET_ID[-6:],
        formula_values=formula_values,
    )
    Path("mainwatchlist-sheet-audit.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    run()
