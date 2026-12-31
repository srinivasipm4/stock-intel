import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def load_functions(names, namespace):
    nodes = [
        node for node in TREE.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "stock-intel.py", "exec"), namespace)


class WeeklyDeclineAlertTests(unittest.TestCase):
    def setUp(self):
        self.post = Mock()
        self.namespace = {
            "requests": SimpleNamespace(post=self.post),
            "ALERT_WEB_APP_URL": "https://example.invalid/apps-script",
            "ALERT_API_SECRET": "test-secret",
        }
        load_functions(
            {"weekly_decline_state_request", "claim_weekly_decline", "complete_weekly_decline"},
            self.namespace,
        )
        self.response = SimpleNamespace(
            raise_for_status=Mock(),
            json=Mock(return_value={"success": True, "claimed": True, "token": "t1"}),
        )
        self.post.return_value = self.response

    def test_claim_sends_weekly_value_to_atomic_endpoint(self):
        result = self.namespace["claim_weekly_decline"]("NSE:ABC", -22.5)
        self.assertTrue(result["claimed"])
        args, kwargs = self.post.call_args
        self.assertEqual(args[0], "https://example.invalid/apps-script")
        self.assertEqual(kwargs["json"], {
            "secret": "test-secret",
            "type": "weekly_decline_claim",
            "stock": "NSE:ABC",
            "weeklyChange": -22.5,
        })
        self.assertEqual(kwargs["timeout"], 30)

    def test_completion_reports_delivery_outcome(self):
        self.namespace["complete_weekly_decline"]("NSE:ABC", "t1", False)
        payload = self.post.call_args.kwargs["json"]
        self.assertEqual(payload["type"], "weekly_decline_complete")
        self.assertEqual(payload["token"], "t1")
        self.assertFalse(payload["delivered"])

    def test_endpoint_errors_fail_closed(self):
        self.response.json.return_value = {"success": False, "error": "unauthorized"}
        with self.assertRaises(RuntimeError):
            self.namespace["claim_weekly_decline"]("NSE:ABC", -25)

    def test_watchlist_alert_loop_uses_weekly_field_not_daily_thresholds(self):
        source = SOURCE
        self.assertIn('raw_weekly_change = stock_row.get("Weekly % Change")', source)
        self.assertIn('claim = claim_weekly_decline(stock, weekly_change)', source)
        self.assertIn('movement_window="week"', source)
        self.assertNotIn("for threshold, level in THRESHOLDS", source)
        self.assertNotIn('raw_price_change = stock_row.get("Change")', source)


if __name__ == "__main__":
    unittest.main()
