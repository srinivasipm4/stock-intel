import ast
import logging
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef) and node.name == "log_telegram_message"
)


class FakeWorksheet:
    def __init__(self, headers=None):
        self.headers = list(headers or [])
        self.rows = []
        self.append_calls = []

    def row_values(self, row_number):
        return self.headers if row_number == 1 else []

    def append_row(self, values, value_input_option=None):
        self.append_calls.append(value_input_option)
        self.rows.append(list(values))
        if not self.headers:
            self.headers = list(values)


class FakeSpreadsheet:
    def __init__(self, worksheet=None, add_error=None):
        self.sheet = worksheet
        self.add_error = add_error
        self.add_calls = 0

    def worksheet(self, title):
        if self.sheet is None:
            raise WorksheetNotFound(title)
        return self.sheet

    def add_worksheet(self, **kwargs):
        self.add_calls += 1
        if self.add_error:
            raise self.add_error
        self.sheet = FakeWorksheet()
        return self.sheet


class WorksheetNotFound(Exception):
    pass


class TelegramLogTests(unittest.TestCase):
    def setUp(self):
        self.sheet = FakeWorksheet()
        self.spreadsheet = FakeSpreadsheet(self.sheet)
        self.connect = Mock(return_value=self.spreadsheet)
        self.namespace = {
            "_TELEGRAM_LOG_WORKSHEET": None,
            "_TELEGRAM_LOG_HEADERS": [
                "timestamp_ist", "action", "message_id",
                "run_id", "run_mode", "message_text",
            ],
            "TELEGRAM_LOG_TAB": "Telegram_Log",
            "connect_to_spreadsheet": self.connect,
            "gspread": SimpleNamespace(
                exceptions=SimpleNamespace(WorksheetNotFound=WorksheetNotFound)
            ),
            "datetime": datetime,
            "IST": timezone.utc,
            "os": SimpleNamespace(getenv=lambda *args: ""),
            "DAILY_BATCH_RUN": False,
            "logging": logging,
        }
        exec(
            compile(
                ast.Module(body=[FUNCTION], type_ignores=[]),
                "stock-intel.py",
                "exec",
            ),
            self.namespace,
        )
        self.log = self.namespace["log_telegram_message"]

    def test_creates_tab_headers_and_archives_successful_send(self):
        spreadsheet = FakeSpreadsheet()
        self.namespace["connect_to_spreadsheet"] = Mock(return_value=spreadsheet)
        self.log("SEND", 123, "Alert: NSE:ABC crossed -20%")
        self.assertEqual(spreadsheet.add_calls, 1)
        self.assertEqual(
            spreadsheet.sheet.headers,
            self.namespace["_TELEGRAM_LOG_HEADERS"],
        )
        self.assertEqual(spreadsheet.sheet.rows[1][1:], [
            "SEND", "123", "", "watchlist",
            "Alert: NSE:ABC crossed -20%",
        ])
        self.assertTrue(all(
            option == "RAW" for option in spreadsheet.sheet.append_calls
        ))

    def test_archives_edit_and_reuses_cached_worksheet(self):
        self.log("SEND", 123, "Original alert")
        self.log("EDIT", 123, "Alert with AI analysis")
        self.assertEqual(self.connect.call_count, 1)
        self.assertEqual(self.sheet.rows[1][1:], [
            "SEND", "123", "", "watchlist", "Original alert"
        ])
        self.assertEqual(self.sheet.rows[2][1:], [
            "EDIT", "123", "", "watchlist", "Alert with AI analysis"
        ])

    def test_recovers_if_another_run_created_tab_concurrently(self):
        spreadsheet = FakeSpreadsheet(
            worksheet=None,
            add_error=RuntimeError("already exists"),
        )
        created_by_other_run = FakeWorksheet()
        spreadsheet.sheet = None
        original_worksheet = spreadsheet.worksheet

        def worksheet_after_race(title):
            if spreadsheet.sheet is None:
                spreadsheet.sheet = created_by_other_run
            return original_worksheet(title)

        spreadsheet.worksheet = worksheet_after_race
        self.namespace["connect_to_spreadsheet"] = Mock(return_value=spreadsheet)
        self.log("SEND", 456, "Concurrent run alert")
        self.assertEqual(created_by_other_run.rows[1][1], "SEND")

    def test_unexpected_headers_fail_closed_without_archiving_row(self):
        bad_sheet = FakeWorksheet(headers=["wrong", "headers"])
        spreadsheet = FakeSpreadsheet(bad_sheet)
        self.namespace["connect_to_spreadsheet"] = Mock(return_value=spreadsheet)
        with self.assertLogs(level="ERROR"):
            self.log("SEND", 789, "Do not append to malformed sheet")
        self.assertEqual(bad_sheet.rows, [])
        self.assertIsNone(self.namespace["_TELEGRAM_LOG_WORKSHEET"])

    def test_sheets_failure_is_best_effort(self):
        self.namespace["connect_to_spreadsheet"] = Mock(
            side_effect=RuntimeError("Sheets unavailable")
        )
        with self.assertLogs(level="ERROR"):
            self.log("SEND", 999, "Telegram delivery already succeeded")
        # The function deliberately swallows the Sheets error.
        self.assertIsNone(self.namespace["_TELEGRAM_LOG_WORKSHEET"])


if __name__ == "__main__":
    unittest.main()
