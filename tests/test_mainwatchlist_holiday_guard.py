import ast
import logging
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from market_calendar import is_market_trading_day, is_supported_market_calendar_year

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
RUN_DAILY = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "run_daily_mainwatchlist_batch"
)
IST = ZoneInfo("Asia/Kolkata")


class MainWatchlistHolidayGuardTests(unittest.TestCase):
    def run_batch_at(self, now):
        datetime_provider = Mock()
        datetime_provider.now.return_value = now
        connect_to_spreadsheet = Mock()
        namespace = {
            "datetime": datetime_provider,
            "IST": IST,
            "is_market_trading_day": is_market_trading_day,
            "is_supported_market_calendar_year": is_supported_market_calendar_year,
            "logging": logging,
            "connect_to_spreadsheet": connect_to_spreadsheet,
        }
        exec(
            compile(ast.Module(body=[RUN_DAILY], type_ignores=[]), "stock-intel.py", "exec"),
            namespace,
        )
        namespace["run_daily_mainwatchlist_batch"]()
        return connect_to_spreadsheet

    def test_nse_bse_holiday_skips_before_sheet_or_news_access(self):
        connect = self.run_batch_at(datetime(2027, 1, 26, 17, 15, tzinfo=IST))
        connect.assert_not_called()

    def test_weekend_skips_before_sheet_or_news_access(self):
        connect = self.run_batch_at(datetime(2027, 1, 2, 17, 15, tzinfo=IST))
        connect.assert_not_called()

    def test_unverified_calendar_year_fails_closed_before_sheet_or_news_access(self):
        connect = self.run_batch_at(datetime(2028, 1, 3, 17, 15, tzinfo=IST))
        connect.assert_not_called()


class MarketCalendarTests(unittest.TestCase):
    def test_official_weekday_holidays_are_closed(self):
        self.assertFalse(is_market_trading_day(datetime(2026, 5, 1, 12, tzinfo=IST)))
        self.assertFalse(is_market_trading_day(datetime(2027, 10, 29, 12, tzinfo=IST)))

    def test_ordinary_weekday_is_open_and_weekends_are_closed(self):
        self.assertTrue(is_market_trading_day(datetime(2027, 1, 1, 12, tzinfo=IST)))
        self.assertFalse(is_market_trading_day(datetime(2027, 1, 2, 12, tzinfo=IST)))

    def test_calendar_maintenance_is_explicit(self):
        self.assertTrue(is_supported_market_calendar_year(2026))
        self.assertTrue(is_supported_market_calendar_year(2027))
        self.assertFalse(is_supported_market_calendar_year(2028))


if __name__ == "__main__":
    unittest.main()

