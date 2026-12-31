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
                ["Date", "Stock", "Alert Level", "Price Change"],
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
