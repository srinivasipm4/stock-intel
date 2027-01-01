import ast
import logging
import time
from datetime import datetime
import unittest
import unittest.mock
from pathlib import Path

import requests

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
FUNCTION_NAMES = {
    "select_mainwatchlist_batch", "_disable_ai_provider",
    "_ai_provider_is_disabled", "_record_ai_provider_failure",
    "_get_ai_error_status_code", "_get_ai_retry_after_seconds",
    "_ai_provider_usage_entry", "_record_ai_provider_attempt",
    "_record_ai_provider_success", "_log_ai_provider_usage_summary",
    "_call_ai_with_retries",
}
ASSIGN_NAMES = {
    "MAINWATCHLIST_NORMAL_BATCH_SIZE", "MAINWATCHLIST_ROTATION_DAYS", "MAINWATCHLIST_COMPLETED_STATUSES", "MAINWATCHLIST_ERROR_RETRY_DAYS",
    "AI_RETRYABLE_STATUS_CODES", "AI_MAX_RETRY_ATTEMPTS",
    "AI_MAX_RETRY_DELAY_SECONDS", "AI_PROVIDER_DISABLED",
    "AI_PROVIDER_USAGE",
}
nodes = []
for node in TREE.body:
    if isinstance(node, ast.FunctionDef) and node.name in FUNCTION_NAMES:
        nodes.append(node)
    elif isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id in ASSIGN_NAMES
        for target in node.targets
    ):
        nodes.append(node)

def _normalise_daily_log_date(value):
    return str(value or "")[:10]

NAMESPACE = {
    "logging": logging, "time": time, "requests": requests, "datetime": datetime,
    "_normalise_daily_log_date": _normalise_daily_log_date,
}
exec(compile(ast.Module(body=nodes, type_ignores=[]), "stock-intel.py", "exec"), NAMESPACE)


class MainWatchlistRotationTests(unittest.TestCase):
    def setUp(self):
        NAMESPACE["AI_PROVIDER_DISABLED"].clear()

    def make_stocks(self, count=40):
        return [{
            "CODE": f"NSE:S{i:03d}", "STOCK": f"Stock {i}",
            "_weekly_change_parsed": -25.0 if i in (0, 1) else -2.0,
            "_fresh_weekly_crossing": i in (0, 1),
        } for i in range(count)]

    def test_priority_stocks_always_selected_and_normal_batch_limited(self):
        selected = NAMESPACE["select_mainwatchlist_batch"](
            self.make_stocks(), "2026-12-23", [], max_normal_stocks=12
        )
        self.assertEqual(len(selected), 14)
        self.assertEqual([s["CODE"] for s in selected[:2]], ["NSE:S000", "NSE:S001"])
        self.assertEqual([s["CODE"] for s in selected[2:]],
                         [f"NSE:S{i:03d}" for i in range(2, 14)])

    def test_fortnightly_rotation_reselects_completed_stocks_after_14_days(self):
        progress = [
            {"stockCode": f"NSE:S{i:03d}", "runDate": "2026-12-02", "status": "ANALYSED"}
            for i in range(2, 14)
        ]
        progress.append({"stockCode": "NSE:S014", "runDate": "2026-12-22", "status": "ERROR"})
        selected = NAMESPACE["select_mainwatchlist_batch"](
            self.make_stocks(), "2026-12-23", progress, max_normal_stocks=12
        )
        normal = [s["CODE"] for s in selected if s["_weekly_change_parsed"] > -20]
        self.assertEqual(normal, [f"NSE:S{i:03d}" for i in range(15, 27)])

    def test_old_error_becomes_eligible_after_three_day_cooldown(self):
        progress = [{"stockCode": "NSE:S002", "runDate": "2026-12-01", "status": "ERROR"}]
        selected = NAMESPACE["select_mainwatchlist_batch"](
            self.make_stocks(), "2026-12-04", progress, max_normal_stocks=1
        )
        self.assertEqual(selected[-1]["CODE"], "NSE:S002")

    def test_recent_progress_still_waits_for_fortnightly_interval(self):
        progress = [{"stockCode": "NSE:S002", "runDate": "2026-11-30", "status": "ANALYSED"}]
        selected = NAMESPACE["select_mainwatchlist_batch"](
            self.make_stocks(), "2026-12-01", progress, max_normal_stocks=1
        )
        self.assertEqual(selected[-1]["CODE"], "NSE:S003")


class AIProviderCircuitBreakerTests(unittest.TestCase):
    def test_nvidia_nim_is_configured_as_fallback(self):
        self.assertIn("https://integrate.api.nvidia.com/v1/chat/completions", SOURCE)
        self.assertIn("NVIDIA_NIM_API_KEY", SOURCE)
        self.assertIn("nvidia/nemotron-3.5-lightning-30b-a3b", SOURCE)
        self.assertIn("Cloudflare Workers AI sentiment analysis failed", SOURCE)
        self.assertIn("CLOUDFLARE_ACCOUNT_ID", SOURCE)

    def test_cloudflare_uses_active_lightweight_model(self):
        self.assertIn('"@cf/meta/llama-3.1-8b-instruct-fast"', SOURCE)
        self.assertIn('/ai/v1/chat/completions', SOURCE)

    def setUp(self):
        NAMESPACE["AI_PROVIDER_DISABLED"].clear()

    def test_http_429_disables_provider_without_retrying(self):
        from types import SimpleNamespace
        response = SimpleNamespace(status_code=429, headers={"Retry-After": "600"})
        error = requests.exceptions.HTTPError("429 rate limited", response=response)
        request = unittest.mock.Mock(side_effect=error)
        with self.assertRaises(requests.exceptions.HTTPError):
            NAMESPACE["_call_ai_with_retries"]("Groq", request)
        self.assertEqual(request.call_count, 1)
        self.assertTrue(NAMESPACE["_ai_provider_is_disabled"]("Groq"))

    def test_next_stock_skips_provider_after_circuit_breaker_opens(self):
        NAMESPACE["_disable_ai_provider"]("OpenRouter", "HTTP 429")
        request = unittest.mock.Mock(return_value="should not be called")
        with self.assertRaises(RuntimeError):
            NAMESPACE["_call_ai_with_retries"]("OpenRouter", request)
        request.assert_not_called()

    def test_permanent_http_410_disables_provider_for_rest_of_run(self):
        from types import SimpleNamespace
        response = SimpleNamespace(status_code=410, headers={})
        error = requests.exceptions.HTTPError("410 Gone", response=response)
        request = unittest.mock.Mock(side_effect=error)
        with self.assertRaises(requests.exceptions.HTTPError):
            NAMESPACE["_call_ai_with_retries"]("Cloudflare Workers AI", request)
        self.assertEqual(request.call_count, 1)
        self.assertTrue(NAMESPACE["_ai_provider_is_disabled"]("Cloudflare Workers AI"))

    def test_transient_503_gets_only_one_retry(self):
        from types import SimpleNamespace
        response = SimpleNamespace(status_code=503, headers={})
        error = requests.exceptions.HTTPError("503 unavailable", response=response)
        request = unittest.mock.Mock(side_effect=[error, "ok"])
        self.assertEqual(NAMESPACE["_call_ai_with_retries"]("Groq", request), "ok")
        self.assertEqual(request.call_count, 2)

    def test_provider_usage_counts_successful_requests(self):
        NAMESPACE["AI_PROVIDER_USAGE"].clear()
        request = unittest.mock.Mock(return_value="ok")
        result = NAMESPACE["_call_ai_with_retries"]("Groq", request)
        self.assertEqual(result, "ok")
        self.assertEqual(NAMESPACE["AI_PROVIDER_USAGE"]["Groq"], {
            "attempts": 1, "successes": 1, "failures": 0,
            "rate_limited": 0, "skipped": 0
        })

    def test_provider_usage_counts_retry_and_final_success(self):
        NAMESPACE["AI_PROVIDER_USAGE"].clear()
        from types import SimpleNamespace
        response = SimpleNamespace(status_code=503, headers={})
        error = requests.exceptions.HTTPError("503 unavailable", response=response)
        request = unittest.mock.Mock(side_effect=[error, "ok"])
        self.assertEqual(NAMESPACE["_call_ai_with_retries"]("Groq", request), "ok")
        self.assertEqual(NAMESPACE["AI_PROVIDER_USAGE"]["Groq"], {
            "attempts": 2, "successes": 1, "failures": 1,
            "rate_limited": 0, "skipped": 0
        })

    def test_rate_limit_counts_failure_and_later_breaker_skips(self):
        NAMESPACE["AI_PROVIDER_USAGE"].clear()
        from types import SimpleNamespace
        response = SimpleNamespace(status_code=429, headers={"Retry-After": "600"})
        error = requests.exceptions.HTTPError("429 rate limited", response=response)
        request = unittest.mock.Mock(side_effect=error)
        with self.assertRaises(requests.exceptions.HTTPError):
            NAMESPACE["_call_ai_with_retries"]("Groq", request)
        blocked_request = unittest.mock.Mock(return_value="must not run")
        with self.assertRaises(RuntimeError):
            NAMESPACE["_call_ai_with_retries"]("Groq", blocked_request)
        blocked_request.assert_not_called()
        self.assertEqual(NAMESPACE["AI_PROVIDER_USAGE"]["Groq"], {
            "attempts": 1, "successes": 0, "failures": 1,
            "rate_limited": 1, "skipped": 1
        })


if __name__ == "__main__":
    unittest.main()

