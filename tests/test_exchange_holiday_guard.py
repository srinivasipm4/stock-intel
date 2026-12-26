import ast
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
FUNCTION_NAMES = {"exchange_holiday_name", "is_market_hours"}
ASSIGN_NAMES = {"EXCHANGE_TRADING_HOLIDAYS"}
nodes = []
for node in TREE.body:
    if isinstance(node, ast.FunctionDef) and node.name in FUNCTION_NAMES:
        nodes.append(node)
    elif isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id in ASSIGN_NAMES
        for target in node.targets
    ):
        nodes.append(node)

NAMESPACE = {"datetime": datetime, "date": date, "IST": ZoneInfo("Asia/Kolkata")}
exec(compile(ast.Module(body=nodes, type_ignores=[]), "stock-intel.py", "exec"), NAMESPACE)


class ExchangeHolidayGuardTests(unittest.TestCase):
    def market_time(self, year, month, day, hour=10, minute=0):
        return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo("Asia/Kolkata"))

    def test_christmas_2026_is_not_a_market_day(self):
        self.assertEqual(
            NAMESPACE["exchange_holiday_name"](date(2026, 12, 25)),
            "Christmas",
        )
        self.assertFalse(NAMESPACE["is_market_hours"](self.market_time(2026, 12, 25)))

    def test_added_january_15_2026_holiday_is_blocked(self):
        self.assertFalse(NAMESPACE["is_market_hours"](self.market_time(2026, 1, 15)))

    def test_normal_weekday_during_market_hours_is_allowed(self):
        self.assertTrue(NAMESPACE["is_market_hours"](self.market_time(2026, 12, 24)))

    def test_weekends_are_blocked(self):
        self.assertFalse(NAMESPACE["is_market_hours"](self.market_time(2026, 12, 26)))

    def test_outside_market_hours_is_blocked(self):
        self.assertFalse(NAMESPACE["is_market_hours"](self.market_time(2026, 12, 24, 15, 30)))

    def test_2027_official_holiday_is_blocked(self):
        self.assertEqual(
            NAMESPACE["exchange_holiday_name"](date(2027, 10, 29)),
            "Diwali Laxmi Pujan",
        )
        self.assertFalse(NAMESPACE["is_market_hours"](self.market_time(2027, 10, 29)))

    def test_unconfigured_year_fails_closed(self):
        self.assertEqual(
            NAMESPACE["exchange_holiday_name"](date(2028, 1, 4)),
            "holiday calendar not configured for 2028",
        )
        self.assertFalse(NAMESPACE["is_market_hours"](self.market_time(2028, 1, 4)))

    def test_workflow_cron_is_bounded_to_market_window(self):
        workflow = Path(".github/workflows/stock-intel.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "33,43,53 3 * * 1-5"', workflow)
        self.assertIn('cron: "3,13,23,33,43,53 4-9 * * 1-5"', workflow)
        self.assertNotIn('cron: "3,13,23,33,43,53 * * 1-5"', workflow)


if __name__ == "__main__":
    unittest.main()

# Keep this focused regression suite in the repository-wide unittest discovery run.
