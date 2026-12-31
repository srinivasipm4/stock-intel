import ast
import logging
import os
import re
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo


SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def load_function(name, namespace):
    node = next(
        item for item in TREE.body
        if isinstance(item, ast.FunctionDef) and item.name == name
    )
    exec(
        compile(ast.Module(body=[node], type_ignores=[]), "stock-intel.py", "exec"),
        namespace
    )
    return namespace[name]


class MarketauxCollectorTests(unittest.TestCase):
    def setUp(self):
        self.namespace = {
            "os": os,
            "re": re,
            "logging": logging,
            "requests": SimpleNamespace(get=Mock()),
            "datetime": datetime,
            "timedelta": timedelta,
            "IST": ZoneInfo("Asia/Kolkata"),
            "NEWS_PROVIDER_USAGE": {},
            "NEWS_PROVIDER_DISABLED": {}
        }
        for helper in (
            "_news_usage_entry", "_news_provider_is_disabled",
            "_record_news_provider_failure", "_get_ai_error_status_code"
        ):
            load_function(helper, self.namespace)
        self.collect = load_function("collect_marketaux_news", self.namespace)

    def test_one_request_filters_indian_mainwatchlist_symbols_and_normalizes_entities(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "data": [{
                "uuid": "article-123",
                "title": "ABC Industries wins a major order",
                "url": "https://news.example/abc",
                "source": "Example Financial News",
                "published_at": "2026-12-23T08:00:00Z",
                "description": "ABC Industries announced a new order.",
                "snippet": "The company disclosed a new order.",
                "entities": [{
                    "name": "ABC Industries Limited",
                    "symbol": "ABCIND",
                    "exchange": "NSE",
                    "country": "IN",
                    "type": "equity",
                    "sentiment_score": 0.42
                }]
            }]
        }
        get = self.namespace["requests"].get
        get.return_value = response

        stocks = [
            {"CODE": "NSE:ABCIND"},
            {"CODE": "BSE:500123"},
            {"CODE": "NSE:ABCIND"},
            {"CODE": "NSE:XYZ-RE"},
            {"CODE": "NSE:M&M"}
        ]
        with patch.dict(os.environ, {"MARKETAUX_API_KEY": "test-token"}):
            articles = self.collect(stocks)

        get.assert_called_once()
        args, kwargs = get.call_args
        self.assertEqual(args[0], "https://api.marketaux.com/v1/news/all")
        params = kwargs["params"]
        self.assertEqual(params["symbols"], "ABCIND,XYZ-RE,M&M")
        self.assertEqual(params["countries"], "IN")
        self.assertEqual(params["filter_entities"], "true")
        self.assertEqual(params["language"], "en")
        self.assertEqual(params["limit"], 3)
        self.assertNotIn("test-token", str(articles))
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["provider"], "Marketaux")
        self.assertEqual(articles[0]["company_names"], ["ABC Industries Limited"])
        self.assertEqual(articles[0]["security_codes"], ["ABCIND"])
        self.assertIn("new order", articles[0]["description"])
        self.assertEqual(articles[0]["entities"][0]["sentiment_score"], 0.42)

    def test_missing_api_key_skips_request(self):
        get = self.namespace["requests"].get
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.collect([{"CODE": "NSE:ABC"}]), [])
        get.assert_not_called()

    def test_numeric_bse_codes_alone_do_not_trigger_broad_marketaux_request(self):
        get = self.namespace["requests"].get
        with patch.dict(os.environ, {"MARKETAUX_API_KEY": "test-token"}):
            self.assertEqual(self.collect([{"CODE": "BSE:500123"}]), [])
        get.assert_not_called()

    def test_api_failure_is_non_fatal(self):
        get = self.namespace["requests"].get
        get.side_effect = RuntimeError("quota exceeded")
        with patch.dict(os.environ, {"MARKETAUX_API_KEY": "test-token"}):
            self.assertEqual(self.collect([{"CODE": "NSE:ABC"}]), [])
        get.assert_called_once()


class DailyBatchMarketauxIntegrationTests(unittest.TestCase):
    def test_marketaux_is_called_once_and_deduplicated_against_rss(self):
        namespace = {
            "logging": logging,
            "is_within_news_window": lambda article: True,
            "canonicalize_news_url": lambda url: url.lower().rstrip("/"),
            "collect_google_news_rss": lambda: [{
                "title": "ABC result",
                "link": "https://news.example/abc?utm_source=rss"
            }],
            "collect_exchange_rss": lambda: [],
            "collect_media_rss": lambda: [],
            "collect_government_rss": lambda: [],
            "collect_marketaux_news": Mock(return_value=[
                {
                    "title": "ABC result duplicate",
                    "link": "https://news.example/abc"
                },
                {
                    "title": "XYZ order",
                    "link": "https://news.example/xyz"
                }
            ])
        }
        # Treat tracking parameters as canonical equivalents for this focused
        # integration test, matching the production URL canonicalizer contract.
        namespace["canonicalize_news_url"] = lambda url: (
            url.split("?", 1)[0].lower().rstrip("/")
        )
        collect = load_function("collect_daily_batch_news", namespace)

        result = collect([{"CODE": "NSE:ABC"}, {"CODE": "NSE:XYZ"}])

        namespace["collect_marketaux_news"].assert_called_once_with(
            [{"CODE": "NSE:ABC"}, {"CODE": "NSE:XYZ"}]
        )
        self.assertEqual(
            [article["link"] for article in result],
            ["https://news.example/abc?utm_source=rss", "https://news.example/xyz"]
        )

    def test_marketaux_failure_does_not_block_successful_rss_collection(self):
        namespace = {
            "logging": logging,
            "is_within_news_window": lambda article: True,
            "canonicalize_news_url": lambda url: url,
            "collect_google_news_rss": lambda: [{
                "title": "ABC result", "link": "https://news.example/abc"
            }],
            "collect_exchange_rss": lambda: [],
            "collect_media_rss": lambda: [],
            "collect_government_rss": lambda: [],
            "collect_marketaux_news": Mock(side_effect=RuntimeError("temporary outage"))
        }
        collect = load_function("collect_daily_batch_news", namespace)
        result = collect([{"CODE": "NSE:ABC"}])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["title"], "ABC result")


if __name__ == "__main__":
    unittest.main()
