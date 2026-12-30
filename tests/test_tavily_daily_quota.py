import ast
import logging
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
NODES = [
    item for item in TREE.body
    if isinstance(item, ast.FunctionDef)
    and item.name in {"reserve_provider_credit", "search_tavily_stock_news"}
]


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


class TavilyDailyQuotaTests(unittest.TestCase):
    def load_functions(self, post_mock):
        usage = {}
        disabled = {}
        env = {
            "ALERT_WEB_APP_URL": "https://apps-script.example/exec",
            "ALERT_API_SECRET": "secret",
            "TAVILY_API_KEY": "tavily-test-key",
        }
        namespace = {
            "os": SimpleNamespace(getenv=lambda key: env.get(key)),
            "requests": SimpleNamespace(post=post_mock),
            "logging": logging,
            "re": re,
            "NEWS_PROVIDER_DISABLED": disabled,
            "_news_provider_is_disabled": lambda provider: provider in disabled,
            "_news_usage_entry": lambda provider: usage.setdefault(
                provider,
                {"attempts": 0, "successes": 0, "failures": 0, "rate_limited": 0, "skipped": 0},
            ),
            "_record_news_provider_failure": Mock(),
        }
        exec(compile(ast.Module(body=NODES, type_ignores=[]), "stock-intel.py", "exec"), namespace)
        return namespace, usage, disabled

    def test_reservation_denial_prevents_tavily_search(self):
        post = Mock(return_value=FakeResponse({
            "success": True,
            "allowed": False,
            "used": 950,
            "limit": 950,
            "remaining": 0,
        }))
        ns, usage, disabled = self.load_functions(post)
        result = ns["search_tavily_stock_news"](
            "Test Limited", "NSE:TEST", "Test Limited"
        )
        self.assertEqual(result, [])
        self.assertEqual(post.call_count, 1)
        self.assertEqual(
            post.call_args.kwargs["json"]["type"],
            "provider_usage_reserve",
        )
        self.assertEqual(usage["Tavily"]["skipped"], 1)

    def test_basic_news_search_uses_one_credit_and_reserves_first(self):
        post = Mock(side_effect=[
            FakeResponse({"success": True, "allowed": True, "used": 1, "limit": 950, "remaining": 949, "dailyRemaining": 29, "chargedBucket": "MAINWATCHLIST"}),
            FakeResponse({
                "request_id": "tavily-test",
                "usage": {"credits": 1},
                "results": [{
                    "title": "Test Limited wins a new order",
                    "url": "https://publisher.example/test-order",
                    "published_date": "2026-12-30T12:00:00+05:30",
                    "content": "The company disclosed a new order.",
                    "source": "Publisher",
                }],
            }),
        ])
        ns, usage, disabled = self.load_functions(post)
        articles = ns["search_tavily_stock_news"](
            "Test Limited", "NSE:TEST", "Test Limited",
            purpose="mainwatchlist_daily", time_range="day"
        )

        self.assertEqual(post.call_count, 2)
        reserve_payload = post.call_args_list[0].kwargs["json"]
        search_payload = post.call_args_list[1].kwargs["json"]
        self.assertEqual(reserve_payload["type"], "provider_usage_reserve")
        self.assertEqual(reserve_payload["provider"], "Tavily")
        self.assertEqual(search_payload["search_depth"], "basic")
        self.assertEqual(search_payload["topic"], "news")
        self.assertEqual(search_payload["time_range"], "day")
        self.assertTrue(search_payload["filter_by_published_date"])
        self.assertFalse(search_payload["auto_parameters"])
        self.assertTrue(search_payload["include_usage"])
        self.assertEqual(articles[0]["provider"], "Tavily")
        self.assertEqual(usage["Tavily"]["successes"], 1)

    def test_reservation_endpoint_failure_fails_closed(self):
        post = Mock(side_effect=RuntimeError("Apps Script unavailable"))
        ns, usage, disabled = self.load_functions(post)
        result = ns["search_tavily_stock_news"](
            "Test Limited", "NSE:TEST", "Test Limited"
        )
        self.assertEqual(result, [])
        self.assertEqual(post.call_count, 1)
        self.assertEqual(usage["Tavily"]["attempts"], 0)


    def test_tavily_budget_constants_match_the_agreed_monthly_allocation(self):
        assignments = {}
        for node in TREE.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        try:
                            assignments[target.id] = ast.literal_eval(node.value)
                        except (ValueError, TypeError):
                            pass
        self.assertEqual(assignments["TAVILY_MONTHLY_PROJECT_CREDIT_LIMIT"], 950)
        self.assertEqual(assignments["MAINWATCHLIST_TAVILY_MONTHLY_ALLOCATION"], 700)
        self.assertEqual(assignments["WATCHLIST_TAVILY_MONTHLY_ALLOCATION"], 100)
        self.assertEqual(assignments["TAVILY_MONTHLY_RESERVE"], 150)
        self.assertEqual(assignments["MAINWATCHLIST_TAVILY_DAILY_LIMIT"], 30)
        self.assertEqual(assignments["WATCHLIST_TAVILY_DAILY_LIMIT"], 10)
        self.assertEqual(
            assignments["TAVILY_MONTHLY_PROJECT_CREDIT_LIMIT"],
            assignments["MAINWATCHLIST_TAVILY_MONTHLY_ALLOCATION"]
            + assignments["WATCHLIST_TAVILY_MONTHLY_ALLOCATION"]
            + assignments["TAVILY_MONTHLY_RESERVE"],
        )


if __name__ == "__main__":
    unittest.main()
