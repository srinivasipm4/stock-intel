import unittest

from sheet_audit import build_report, rows_to_records


class SheetAuditTests(unittest.TestCase):
    def test_all_ten_tabs_are_reported_and_missing_tabs_are_explicit(self):
        report = build_report({"Watchlist": [["CODE"], ["NSE:ABC"]]}, "now", "suffix")
        self.assertEqual(len(report["tabs"]), 10)
        self.assertEqual(len(report["missing_tabs"]), 9)
        self.assertTrue(report["read_only"])

    def test_duplicate_and_blank_stock_codes_are_counted(self):
        report = build_report({
            "MainWatchlist": [
                ["CODE", "Weekly % Change"], ["NSE:ABC", "-21%"],
                ["", "-3%"], ["NSE:ABC", "-4%"], ["NSE:XYZ", "-1%"],
            ]
        }, "now", "suffix")
        entry = report["tabs"]["MainWatchlist"]
        self.assertEqual(entry["blank_code_rows"], 1)
        self.assertEqual(entry["duplicate_code_count"], 1)
        self.assertEqual(entry["unique_stock_codes"], 2)

    def test_every_error_record_is_extracted_with_row_and_context(self):
        report = build_report({
            "Daily_Batch_Log": [
                ["runDate", "stockCode", "stockName", "status", "error", "priority"],
                ["2026-12-23", "BOM:526081", "Example", "ERROR",
                 "'tuple' object has no attribute 'get'", "NORMAL"],
                ["2026-12-24", "BOM:526081", "Example", "ANALYSED", "", "NORMAL"],
                ["2026-12-25", "NSE:ABC", "ABC", "ERROR", "timeout", "PRIORITY"],
            ]
        }, "now", "suffix")
        entry = report["tabs"]["Daily_Batch_Log"]
        self.assertEqual(entry["error_record_count"], 2)
        self.assertEqual(entry["error_records"][0]["sheet_row"], 2)
        self.assertEqual(entry["error_records"][0]["stock_code"], "BOM:526081")
        self.assertIn("tuple", entry["error_records"][0]["error"])
        self.assertEqual(entry["error_record_count"], 2)
        self.assertEqual(entry["nonterminal_error_text_count"], 0)

    def test_telegram_sends_and_edits_are_separated_by_run_mode(self):
        report = build_report({
            "Telegram_Log": [
                ["timestamp_ist", "action", "message_id", "run_id", "run_mode", "message_text"],
                ["2026-12-31 10:00:00", "SEND", "1", "10", "watchlist", "daily -2%"],
                ["2026-12-31 17:05:00", "SEND", "2", "11", "daily_mainwatchlist", "weekly -20%"],
                ["2026-12-31 17:06:00", "EDIT", "2", "11", "daily_mainwatchlist", "weekly -20% with AI"],
            ]
        }, "now", "suffix")
        entry = report["tabs"]["Telegram_Log"]
        self.assertEqual(entry["send_count"], 2)
        self.assertEqual(entry["edit_count"], 1)
        self.assertEqual(
            [row["run_mode"] for row in entry["send_records"]],
            ["watchlist", "daily_mainwatchlist"],
        )

    def test_alert_log_rows_are_reported_without_assuming_fixed_schema(self):
        report = build_report({
            "Alert_Log": [
                ["Date", "Stock", "Alert_Log", "Price Change"],
                ["2026-12-31", "NSE:ABC", "-2%", "-2.1%"],
            ]
        }, "now", "suffix")
        alert = report["tabs"]["Alert_Log"]["alert_records"][0]
        self.assertEqual(alert["stock"], "NSE:ABC")
        self.assertEqual(alert["level"], "-2%")
        self.assertEqual(alert["price_change"], "-2.1%")

    def test_short_rows_and_duplicate_headers_are_handled(self):
        headers, records = rows_to_records([
            ["CODE", "Status", "Status"], ["NSE:ABC", "ERROR"],
        ])
        self.assertEqual(headers, ["CODE", "Status", "Status"])
        self.assertEqual(records[0]["CODE"], "NSE:ABC")
        self.assertEqual(records[0]["Status"], "ERROR")
        self.assertEqual(records[0]["column_3"], "")

    def test_nonterminal_error_text_is_not_counted_as_status_error(self):
        report = build_report({
            "Daily_Batch_Log": [
                ["runDate", "stockCode", "status", "error"],
                ["2026-12-15", "NSE:ABC", "ANALYSED", "ConnectionResetError"],
                ["2026-12-23", "NSE:XYZ", "ERROR", "AI analysis failed"],
            ]
        }, "now", "suffix")
        entry = report["tabs"]["Daily_Batch_Log"]
        self.assertEqual(entry["error_record_count"], 1)
        self.assertEqual(entry["nonterminal_error_text_count"], 1)
        self.assertEqual(entry["error_records"][0]["stock_code"], "NSE:XYZ")

    def test_blank_mainwatchlist_row_has_exact_sheet_row_and_values(self):
        report = build_report({
            "MainWatchlist": [["CODE", "Name"], ["NSE:ABC", "ABC"], ["", "Blank code"]]
        }, "now", "suffix")
        detail = report["tabs"]["MainWatchlist"]["blank_code_row_details"][0]
        self.assertEqual(detail["sheet_row"], 3)
        self.assertEqual(detail["values"]["Name"], "Blank code")

    def test_watchlist_formula_diagnostics_are_preserved(self):
        report = build_report(
            {"Watchlist": [["CODE"], ["NSE:ABC"], ["NSE:XYZ"]]},
            "now", "suffix",
            formula_values={"Watchlist": [["CODE"], ["=A2"], ["=A3"]]},
        )
        entry = report["tabs"]["Watchlist"]
        self.assertEqual(entry["row_count_excluding_header"], 2)
        self.assertEqual(entry["first_rows_formulas"][1][0], "=A2")

    def test_telegram_send_is_reconciled_by_stock_and_date(self):
        report = build_report({
            "Daily_Batch_Log": [
                ["RunDate", "StockCode", "WeeklyChange", "Priority", "Status", "TelegramSentAt", "Error"],
                ["2026-12-31", "NSE:CUPID", "-28.00%", "PRIORITY", "TELEGRAM_SENT", "2026-12-31 00:12:25", ""],
            ],
            "Telegram_Log": [
                ["timestamp_ist", "action", "message_id", "run_id", "run_mode", "message_text"],
                ["2026-12-31 00:12:25", "SEND", "1344", "52815137770", "daily_mainwatchlist",
                 "MAINWATCHLIST WEEKLY DECLINE ALERT\\nCode: NSE:CUPID\\nCurrent weekly % change: -28.00%"],
            ],
        }, "now", "suffix")
        item = report["telegram_reconciliation"]["records"][0]
        self.assertEqual(item["stock_code"], "NSE:CUPID")
        self.assertEqual(item["reconciliation_status"], "MATCHED_BY_STOCK_AND_DATE")
        self.assertEqual(item["daily_batch_records"][0]["weekly_change"], "-28.00%")

    def test_telegram_without_daily_match_is_not_claimed_as_failed_delivery(self):
        report = build_report({
            "Daily_Batch_Log": [["RunDate", "StockCode", "Status"]],
            "Telegram_Log": [
                ["timestamp_ist", "action", "message_id", "run_id", "run_mode", "message_text"],
                ["2026-12-28 12:57:51", "SEND", "1343", "52247576497", "daily_mainwatchlist",
                 "Code: BOM:526081"],
            ],
        }, "now", "suffix")
        item = report["telegram_reconciliation"]["records"][0]
        self.assertEqual(item["reconciliation_status"], "NO_MATCH_IN_AVAILABLE_DAILY_BATCH_LOG")
        self.assertEqual(report["telegram_reconciliation"]["unmatched_count"], 1)

    def test_error_recovery_check_uses_later_stock_records(self):
        report = build_report({
            "Daily_Batch_Log": [
                ["RunDate", "StockCode", "Status", "Error"],
                ["2026-12-23", "BOM:526081", "ERROR", "AI analysis failed"],
                ["2026-12-24", "BOM:526081", "ANALYSED", ""],
                ["2026-12-23", "NSE:ABC", "ERROR", "timeout"],
            ]
        }, "now", "suffix")
        checks = report["tabs"]["Daily_Batch_Log"]["error_recovery_checks"]
        self.assertEqual(checks[0]["latest_later_record"]["status"], "ANALYSED")
        self.assertIsNone(checks[1]["latest_later_record"])


class IndependentAlertRuleTests(unittest.TestCase):
    def test_watchlist_daily_thresholds_remain_separate_from_mainwatchlist_weekly_rule(self):
        from pathlib import Path
        source = Path("stock-intel.py").read_text(encoding="utf-8")
        self.assertIn('(-2.0, "-2%")', source)
        self.assertIn('(-5.0, "-5%")', source)
        self.assertIn('(-10.0, "-10%")', source)
        self.assertIn('raw_price_change = stock_row.get("Change")', source)
        self.assertIn('threshold=-20.0', source)
        self.assertIn('stock.get("Weekly % Change")', source)


if __name__ == "__main__":
    unittest.main()
