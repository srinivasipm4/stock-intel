import ast
import logging
import unittest
from datetime import datetime

SOURCE_PATH = "stock-intel.py"


def load_selector():
    with open(SOURCE_PATH, encoding="utf-8") as source_file:
        tree = ast.parse(source_file.read(), filename=SOURCE_PATH)

    wanted = {
        "MAINWATCHLIST_NORMAL_BATCH_SIZE",
        "MAINWATCHLIST_ROTATION_DAYS",
        "MAINWATCHLIST_COMPLETED_STATUSES",
        "MAINWATCHLIST_ERROR_RETRY_DAYS",
        "select_mainwatchlist_batch",
    }
    nodes = [
        node for node in tree.body
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id in wanted
                for target in node.targets
            )
        ) or (
            isinstance(node, ast.FunctionDef)
            and node.name == "select_mainwatchlist_batch"
        )
    ]

    namespace = {
        "datetime": datetime,
        "logging": logging,
        "_normalise_daily_log_date": lambda value: str(value or "")[:10],
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), SOURCE_PATH, "exec"), namespace)
    return namespace["select_mainwatchlist_batch"]


select_batch = load_selector()


class FortnightlyRotationTests(unittest.TestCase):
    def make_stock(self, code, weekly=-1, fresh=False):
        return {
            "CODE": code, "STOCK": code,
            "_weekly_change_parsed": weekly,
            "_fresh_weekly_crossing": fresh
        }

    def test_selects_25_normal_stocks_on_initial_run(self):
        stocks = [self.make_stock(f"S{i:03d}") for i in range(40)]
        selected = select_batch(stocks, "2026-12-23", [], 25)
        self.assertEqual(len(selected), 25)
        self.assertEqual([s["CODE"] for s in selected], [f"S{i:03d}" for i in range(25)])

    def test_completed_stocks_become_due_after_14_calendar_days(self):
        stocks = [self.make_stock("A"), self.make_stock("B")]
        progress = [
            {"stockCode": "A", "runDate": "2026-12-09", "status": "ANALYSED"},
            {"stockCode": "B", "runDate": "2026-12-10", "status": "ANALYSED"},
        ]
        selected = select_batch(stocks, "2026-12-23", progress, 25)
        self.assertEqual([s["CODE"] for s in selected], ["A"])

    def test_error_is_retried_after_three_days(self):
        stocks = [self.make_stock("A"), self.make_stock("B")]
        progress = [
            {"stockCode": "A", "runDate": "2026-12-20", "status": "ERROR"},
            {"stockCode": "B", "runDate": "2026-12-21", "status": "ERROR"},
        ]
        selected = select_batch(stocks, "2026-12-23", progress, 25)
        self.assertEqual([s["CODE"] for s in selected], ["A"])

    def test_only_fresh_crossing_gets_priority_and_precedes_rotation(self):
        stocks = [
            self.make_stock("FRESH", -22, fresh=True),
            self.make_stock("STALE", -24, fresh=False),
            self.make_stock("NORMAL", -3, fresh=False),
        ]
        progress = [
            {"stockCode": "FRESH", "runDate": "2026-12-22", "status": "ERROR"},
        ]
        selected = select_batch(stocks, "2026-12-23", progress, 25)
        self.assertEqual([s["CODE"] for s in selected], ["FRESH", "STALE", "NORMAL"])

    def test_stale_below_threshold_stock_remains_eligible_for_rotation(self):
        stocks = [self.make_stock("STALE", -24, fresh=False)]
        selected = select_batch(stocks, "2026-12-23", [], 25)
        self.assertEqual([s["CODE"] for s in selected], ["STALE"])

    def test_priority_does_not_consume_25_stock_normal_batch_limit(self):
        stocks = [self.make_stock("FRESH", -22, fresh=True)] + [
            self.make_stock(f"N{i:02d}", -2, fresh=False) for i in range(30)
        ]
        selected = select_batch(stocks, "2026-12-23", [], 25)
        self.assertEqual(len(selected), 26)
        self.assertEqual(selected[0]["CODE"], "FRESH")

    def test_same_day_error_is_not_selected_twice(self):
        stocks = [self.make_stock("A")]
        progress = [{"stockCode": "A", "runDate": "2026-12-23", "status": "ERROR"}]
        self.assertEqual(select_batch(stocks, "2026-12-23", progress, 25), [])


if __name__ == "__main__":
    unittest.main()
