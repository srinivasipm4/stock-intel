import ast
import logging
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
WORKFLOW = Path(".github/workflows/stock-intel.yml").read_text(encoding="utf-8")

NODES = [
    node for node in TREE.body
    if (
        isinstance(node, ast.FunctionDef)
        and node.name in {
            "seconds_until_mainwatchlist_ai_start",
            "wait_until_mainwatchlist_ai_start",
            "run_daily_mainwatchlist_batch",
        }
    ) or (
        isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name)
            and target.id in {
                "MAINWATCHLIST_AI_START_HOUR",
                "MAINWATCHLIST_AI_START_MINUTE",
            }
            for target in node.targets
        )
    )
]
IST = ZoneInfo("Asia/Kolkata")
NAMESPACE = {"datetime": datetime, "IST": IST, "logging": logging, "time": time}
exec(compile(ast.Module(body=NODES, type_ignores=[]), "stock-intel.py", "exec"), NAMESPACE)


class MainWatchlistStartGateTests(unittest.TestCase):
    def test_wait_duration_before_1700_ist(self):
        now = datetime(2026, 12, 31, 16, 59, 30, tzinfo=IST)
        self.assertEqual(
            NAMESPACE["seconds_until_mainwatchlist_ai_start"](now),
            30.0,
        )

    def test_naive_datetime_is_interpreted_as_ist(self):
        now = datetime(2026, 12, 31, 16, 0, 0)
        self.assertEqual(
            NAMESPACE["seconds_until_mainwatchlist_ai_start"](now),
            3600.0,
        )

    def test_timezone_aware_datetime_is_converted_to_ist(self):
        now = datetime(2026, 12, 31, 11, 29, 30, tzinfo=timezone.utc)
        self.assertEqual(
            NAMESPACE["seconds_until_mainwatchlist_ai_start"](now),
            30.0,
        )

    def test_at_or_after_1700_ist_does_not_wait(self):
        for now in (
            datetime(2026, 12, 31, 17, 0, 0, tzinfo=IST),
            datetime(2026, 12, 31, 17, 35, 0, tzinfo=IST),
        ):
            with self.subTest(now=now):
                self.assertEqual(
                    NAMESPACE["seconds_until_mainwatchlist_ai_start"](now),
                    0.0,
                )

    def test_wait_rechecks_clock_after_early_wake(self):
        times = iter([
            datetime(2026, 12, 31, 16, 59, 0, tzinfo=IST),
            datetime(2026, 12, 31, 16, 59, 30, tzinfo=IST),
            datetime(2026, 12, 31, 17, 0, 0, tzinfo=IST),
        ])
        sleep_calls = []

        waited = NAMESPACE["wait_until_mainwatchlist_ai_start"](
            now_provider=lambda: next(times),
            sleep_fn=sleep_calls.append,
        )

        self.assertEqual(sleep_calls, [60.0, 30.0])
        self.assertEqual(waited, 90.0)

    def test_already_after_1700_does_not_call_sleep(self):
        sleep_calls = []
        waited = NAMESPACE["wait_until_mainwatchlist_ai_start"](
            now_provider=lambda: datetime(2026, 12, 31, 17, 1, 0, tzinfo=IST),
            sleep_fn=sleep_calls.append,
        )
        self.assertEqual(waited, 0.0)
        self.assertEqual(sleep_calls, [])

    def test_gate_is_after_news_collection_and_before_analysis_and_telegram(self):
        function = next(
            node for node in TREE.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "run_daily_mainwatchlist_batch"
        )
        call_lines = {}
        for node in ast.walk(function):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                call_lines.setdefault(node.func.id, []).append(node.lineno)

        collect_line = min(call_lines["collect_daily_batch_news"])
        gate_line = min(call_lines["wait_until_mainwatchlist_ai_start"])
        ai_line = min(call_lines["analyze_weekly_stock_change"])
        telegram_line = min(call_lines["send_telegram_message"])
        self.assertLess(collect_line, gate_line)
        self.assertLess(gate_line, ai_line)
        self.assertLess(gate_line, telegram_line)

    def test_daily_schedule_is_paused_and_manual_dispatch_is_staging_gated(self):
        self.assertNotRegex(
            WORKFLOW,
            r"(?m)^\s*-\s*cron:\s*['\"]40 9 \* \* \*['\"]",
        )
        self.assertIn("TEMPORARILY PAUSED", WORKFLOW)
        self.assertIn("MAINWATCHLIST_APPS_SCRIPT_STAGING_CONFIRMED", WORKFLOW)
        self.assertIn("MainWatchlist execution remains paused until both staging acceptance and production Apps Script deployment are confirmed.", WORKFLOW)
        self.assertIn("MAINWATCHLIST_APPS_SCRIPT_PRODUCTION_DEPLOYED", WORKFLOW)
        self.assertIn('cron: "33,43,53 3 * * 1-5"', WORKFLOW)
        self.assertIn('cron: "3,13,23,33,43,53 4-9 * * 1-5"', WORKFLOW)


if __name__ == "__main__":
    unittest.main()
