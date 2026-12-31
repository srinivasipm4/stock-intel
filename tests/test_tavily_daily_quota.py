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
    and item.name in {
        "reserve_provider_credit",
        "search_tavily_stock_news",
        "format_tavily_trigger_summary",
        "format_trigger_explanation",
        "enrich_mainwatchlist_news_with_tavily",
        "_normalise_market_field_name",
        "_normalise_stock_code",
        "load_mainwatchlist_lookup",
        "enrich_stocks_from_mainwatchlist",
        "_get_market_field",
        "_is_unavailable_market_value",
        "_market_number",
        "_format_percentage_metric",
        "_format_market_price",
        "_format_pe_ratio",
        "format_market_snapshot",
        "calculate_volume_metrics",
        "get_latest_volume",
    }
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
            "MAIN_WATCHLIST_TAB": "MainWatchlist",
            "requests": SimpleNamespace(post=post_mock),
            "re": re,
            "TAVILY_ADVANCED_SEARCH_CREDITS": 2,
            "MAINWATCHLIST_TAVILY_DAILY_CREDIT_LIMIT": 30,
            "WATCHLIST_TAVILY_DAILY_CREDIT_LIMIT": 50,
            "logging": logging,
            "canonicalize_news_url": lambda url: url.split("?", 1)[0].rstrip("/").lower(),
            "is_within_news_window": lambda article, hours=48: True,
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
        self.assertEqual(post.call_args.kwargs["json"]["credits"], 2)
        self.assertEqual(usage["Tavily"]["skipped"], 1)

    def test_advanced_trigger_search_reserves_two_credits_and_returns_answer(self):
        post = Mock(side_effect=[
            FakeResponse({"success": True, "allowed": True, "used": 2, "limit": 950, "remaining": 948, "dailyRemaining": 58, "chargedBucket": "MAINWATCHLIST"}),
            FakeResponse({
                "request_id": "tavily-test",
                "usage": {"credits": 2},
                "answer": "The company reported weaker quarterly margins and a delayed project award.",
                "results": [{
                    "title": "Test Limited reports lower margins",
                    "url": "https://publisher.example/test-margins",
                    "published_date": "2026-12-30T12:00:00+05:30",
                    "content": "The company disclosed weaker quarterly margins.",
                    "source": "Publisher",
                }],
            }),
        ])
        ns, usage, disabled = self.load_functions(post)
        result = ns["search_tavily_stock_news"](
            "Test Limited", "NSE:TEST", "Test Limited",
            purpose="mainwatchlist_daily", time_range="week",
            movement_change=-21.4, movement_window="week",
            return_answer=True
        )

        self.assertEqual(post.call_count, 2)
        reserve_payload = post.call_args_list[0].kwargs["json"]
        search_payload = post.call_args_list[1].kwargs["json"]
        self.assertEqual(reserve_payload["type"], "provider_usage_reserve")
        self.assertEqual(reserve_payload["provider"], "Tavily")
        self.assertEqual(reserve_payload["credits"], 2)
        self.assertEqual(search_payload["search_depth"], "advanced")
        self.assertEqual(search_payload["include_answer"], "basic")
        self.assertEqual(search_payload["topic"], "news")
        self.assertEqual(search_payload["time_range"], "week")
        self.assertIn("-21.40%", search_payload["query"])
        self.assertTrue(search_payload["filter_by_published_date"])
        self.assertFalse(search_payload["auto_parameters"])
        self.assertTrue(search_payload["include_usage"])
        self.assertEqual(result["articles"][0]["provider"], "Tavily")
        self.assertIn("weaker quarterly margins", result["answer"])
        self.assertEqual(result["credits"], 2)
        self.assertEqual(usage["Tavily"]["successes"], 1)

    def test_reservation_endpoint_failure_fails_closed(self):
        post = Mock(side_effect=RuntimeError("Apps Script unavailable"))
        ns, usage, disabled = self.load_functions(post)
        result = ns["search_tavily_stock_news"](
            "Test Limited", "NSE:TEST", "Test Limited"
        )
        self.assertEqual(result, [])
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs["json"]["credits"], 2)
        self.assertEqual(usage["Tavily"]["attempts"], 0)


    def test_tavily_answer_is_compact_and_has_no_source_or_provider_attribution(self):
        ns, _, _ = self.load_functions(Mock())
        summary = ns["format_tavily_trigger_summary"]({
            "answer": "  Possible cause one.\nPossible cause two. ",
            "credits": 2,
            "articles": [{
                "title": "A relevant company announcement with context",
                "published": "2026-12-30T10:00:00+05:30",
                "link": "https://publisher.example/notice",
            }],
        }, max_chars=45)
        self.assertEqual(summary, "Possible cause one. Possible cause two.")
        self.assertLessEqual(len(summary), 45)
        self.assertNotIn("Tavily", summary)
        self.assertNotIn("Source:", summary)

    def test_mainwatchlist_tavily_ignores_normal_rotation_stocks(self):
        post = Mock(side_effect=[
            FakeResponse({"success": True, "allowed": True, "used": 2, "limit": 950, "remaining": 948, "dailyRemaining": 58, "chargedBucket": "MAINWATCHLIST"}),
            FakeResponse({
                "request_id": "tavily-test",
                "usage": {"credits": 2},
                "answer": "A recent company filing may explain the decline.",
                "results": [{
                    "title": "Company filing",
                    "url": "https://publisher.example/filing",
                    "published_date": "2026-12-30T10:00:00+05:30",
                    "content": "Company filing details.",
                    "source": "Publisher",
                }],
            }),
        ])
        ns, _, _ = self.load_functions(post)
        ns["os"] = SimpleNamespace(getenv=lambda key: "tavily-test-key")
        priority = {
            "CODE": "NSE:TEST",
            "STOCK": "Test Limited",
            "COMPANY": "Test Limited",
            "_fresh_weekly_crossing": True,
            "_priority_crossing_value": -22.5,
        }
        normal = {
            "CODE": "NSE:OTHER",
            "STOCK": "Other Limited",
            "COMPANY": "Other Limited",
            "_fresh_weekly_crossing": False,
        }
        result_news, explanations = ns["enrich_mainwatchlist_news_with_tavily"](
            [normal, priority], []
        )
        self.assertEqual(post.call_count, 2)
        self.assertIn("NSE:TEST", explanations)
        self.assertNotIn("NSE:OTHER", explanations)
        self.assertEqual(
            explanations["NSE:TEST"],
            "A recent company filing may explain the decline."
        )
        self.assertNotIn("Tavily", explanations["NSE:TEST"])
        self.assertEqual(len(result_news), 1)
        self.assertEqual(
            post.call_args_list[0].kwargs["json"]["purpose"],
            "mainwatchlist_daily"
        )
        self.assertEqual(
            post.call_args_list[0].kwargs["json"]["credits"],
            2
        )


    # Mocked sheet tests verify data-source joins without live API calls.
    def test_mainwatchlist_is_indexed_by_normalised_stock_code(self):
        ns, _, _ = self.load_functions(Mock())
        records = [
            {"CODE": "NSE:RELIANCE", "P/E Ratio": 24.5, "SMA": "1.8%",
             "52 Week Low": 1200, "52 Week High": 1600},
            {"Stock Code": "HDFCBANK.NS", "P/E Ratio": 18.2},
        ]
        worksheet = SimpleNamespace(get_all_records=lambda: records)
        spreadsheet = SimpleNamespace(worksheet=lambda name: worksheet)
        lookup = ns["load_mainwatchlist_lookup"](spreadsheet)
        self.assertEqual(set(lookup), {"RELIANCE", "HDFCBANK"})
        self.assertEqual(lookup["RELIANCE"]["P/E Ratio"], 24.5)

    def test_watchlist_values_take_precedence_and_mainwatchlist_fills_gaps(self):
        ns, _, _ = self.load_functions(Mock())
        watchlist = [
            {"CODE": "NSE:RELIANCE", "STOCK": "Reliance",
             "P/E Ratio": 25.1, "SMA": "", "52 Week Low": 1200},
            {"CODE": "NSE:HDFCBANK", "STOCK": "HDFC Bank"},
        ]
        main_lookup = {
            "RELIANCE": {
                "CODE": "RELIANCE", "P/E Ratio": 24.5, "SMA": "1.8%",
                "52 Week Low": 1100, "52 Week High": 1600,
            },
            "HDFCBANK": {
                "CODE": "HDFCBANK", "P/E Ratio": 18.2,
                "52 Week Low": 1400, "52 Week High": 1900,
            },
        }
        enriched = ns["enrich_stocks_from_mainwatchlist"](watchlist, main_lookup)
        self.assertEqual(enriched[0]["P/E Ratio"], 25.1)
        self.assertEqual(enriched[0]["SMA"], "1.8%")
        self.assertEqual(enriched[0]["52 Week Low"], 1200)
        self.assertEqual(enriched[0]["52 Week High"], 1600)
        self.assertEqual(enriched[1]["P/E Ratio"], 18.2)
        self.assertEqual(enriched[1]["52 Week High"], 1900)
        self.assertEqual(watchlist[0]["SMA"], "")

    def test_latest_volume_is_read_from_volume_history(self):
        ns, _, _ = self.load_functions(Mock())
        rows = [
            ["Date", "Stock Code", "Volume"],
            ["2026-12-28", "RELIANCE", "150"],
            ["2026-12-29", "NSE:RELIANCE", "200"],
            ["2026-12-30", "RELIANCE", "275"],
        ]
        self.assertEqual(ns["get_latest_volume"](rows, "NSE:RELIANCE"), 275.0)

    def test_volume_history_matches_stock_codes_with_exchange_prefixes(self):
        ns, _, _ = self.load_functions(Mock())
        rows = [
            ["Date", "Stock Code", "Volume"],
            ["2026-12-29", "RELIANCE", "150"],
            ["2026-12-30", "NSE:RELIANCE", "200"],
        ]
        previous_change, average_multiple = ns["calculate_volume_metrics"](
            rows, "NSE:RELIANCE"
        )
        self.assertAlmostEqual(previous_change, (200.0 - 150.0) / 150.0 * 100.0)
        self.assertIsNone(average_multiple)

    def test_market_snapshot_matches_requested_stock_alert_fields(self):
        ns, _, _ = self.load_functions(Mock())
        snapshot = ns["format_market_snapshot"]({
            "Current Price": 11593.0,
            "P/E Ratio": 13.89,
            "52 Week Low": 8588.0,
            "52 Week High": 12899.0,
            "SMA": 2.79,
            "Volume": 123456,
        }, day_change=-6.0)

        self.assertIn("Current Price: ₹11593.00", snapshot)
        self.assertIn("Day Change: -6.00%", snapshot)
        self.assertIn("P/E Ratio: 13.89", snapshot)
        self.assertIn("52-Week Low/High: ₹8588.00 - ₹12899.00", snapshot)
        self.assertIn("SMA: 2.79%", snapshot)
        self.assertNotIn("Current Volume:", snapshot)
        self.assertNotIn("Tavily", snapshot)
        self.assertNotIn("AI", snapshot)

    def test_market_snapshot_computes_sma_deviation_from_price_and_sma(self):
        ns, _, _ = self.load_functions(Mock())
        snapshot = ns["format_market_snapshot"]({
            "Current Price": 11593.0,
            "P/E Ratio": 13.89,
            "52 Week Low": 8588.0,
            "52 Week High": 12899.0,
            "20 Day SMA": 11278.5,
        }, day_change=-6.0)
        self.assertIn("SMA deviation: 2.79%", snapshot)

    def test_market_snapshot_marks_missing_market_values_unavailable(self):
        ns, _, _ = self.load_functions(Mock())
        snapshot = ns["format_market_snapshot"]({"CODE": "NSE:TEST"}, day_change=-2.5)
        self.assertIn("Current Price: Not available", snapshot)
        self.assertIn("P/E Ratio: Not available", snapshot)
        self.assertIn("52-Week Low/High: Not available - Not available", snapshot)
        self.assertIn("SMA: Not available", snapshot)

    def test_combined_alert_explanation_has_requested_headings_without_provider_names(self):
        ns, _, _ = self.load_functions(Mock())
        message = ns["format_trigger_explanation"](
            "Quarterly margins fell and the company delayed a major project award.",
            (
                "Drop Catalyst / News: A recent filing also reported slower order execution.\\n"
                "Valuation & Technical Context: P/E is 13.89; price remains below "
                "its 52-week high, while SMA is positive.\\n"
                "Actionable Advice: Watch the next filing."
            ),
        )
        self.assertIn("Drop Catalyst / News:", message)
        self.assertIn("Quarterly margins fell", message)
        self.assertIn("Valuation & Technical Context:", message)
        self.assertIn("P/E is 13.89", message)
        self.assertIn("Actionable Advice: Alert", message)
        self.assertNotIn("Tavily", message)
        self.assertNotIn("AI provider", message)
        self.assertNotIn("Gemini", message)
        self.assertNotIn("OpenRouter", message)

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
        self.assertEqual(assignments["MAINWATCHLIST_TAVILY_MONTHLY_ALLOCATION"], 300)
        self.assertEqual(assignments["WATCHLIST_TAVILY_MONTHLY_ALLOCATION"], 500)
        self.assertEqual(assignments["TAVILY_MONTHLY_RESERVE"], 150)
        self.assertEqual(assignments["TAVILY_ADVANCED_SEARCH_CREDITS"], 2)
        self.assertEqual(assignments["MAINWATCHLIST_TAVILY_DAILY_CREDIT_LIMIT"], 30)
        self.assertEqual(assignments["WATCHLIST_TAVILY_DAILY_CREDIT_LIMIT"], 50)
        self.assertEqual(
            assignments["TAVILY_MONTHLY_PROJECT_CREDIT_LIMIT"],
            assignments["MAINWATCHLIST_TAVILY_MONTHLY_ALLOCATION"]
            + assignments["WATCHLIST_TAVILY_MONTHLY_ALLOCATION"]
            + assignments["TAVILY_MONTHLY_RESERVE"],
        )


if __name__ == "__main__":
    unittest.main()
