import ast
import logging
import unittest
from unittest.mock import Mock
from datetime import datetime
from pathlib import Path


SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
NODE = next(
    item for item in TREE.body
    if isinstance(item, ast.FunctionDef) and item.name == "collect_daily_batch_news"
)


class NewsDataDailyBatchIntegrationTests(unittest.TestCase):
    def test_newsdata_is_collected_once_in_daily_batch_and_deduplicated(self):
        newsdata = [{
            "title": "Reliance announces a major investment",
            "link": "https://news.example/reliance",
            "published": "2026-12-30 12:00:00",
            "source": "Example Business",
            "provider": "NewsData.io",
            "breaking_news": True,
        }]
        namespace = {
            "logging": logging,
            "is_within_news_window": lambda article: True,
            "canonicalize_news_url": lambda url: url.split("?", 1)[0].rstrip("/").lower(),
            "collect_google_news_rss": lambda: [{
                "title": "Reliance announces a major investment",
                "link": "https://news.example/reliance?utm_source=rss",
                "published": "2026-12-30 12:00:00",
                "source": "Google News",
                "provider": "Google News RSS",
            }],
            "collect_exchange_rss": lambda: [],
            "collect_media_rss": lambda: [],
            "collect_government_rss": lambda: [],
            "collect_newsdata_breaking_business_news": Mock(return_value=newsdata),
            "collect_marketaux_news": unittest.mock.Mock(return_value=[]),
        }
        collect = compile(ast.Module(body=[NODE], type_ignores=[]), "stock-intel.py", "exec")
        exec(collect, namespace)
        result = namespace["collect_daily_batch_news"]([{"CODE": "NSE:RELIANCE"}])

        namespace["collect_newsdata_breaking_business_news"].assert_called_once_with()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["providers"], ["Google News RSS", "NewsData.io"])
        self.assertTrue(result[0]["breaking_news"])

    def test_newsdata_failure_does_not_block_other_daily_sources(self):
        namespace = {
            "logging": logging,
            "is_within_news_window": lambda article: True,
            "canonicalize_news_url": lambda url: url,
            "collect_google_news_rss": lambda: [{
                "title": "Existing RSS headline",
                "link": "https://news.example/rss",
                "published": "2026-12-30 12:00:00",
            }],
            "collect_exchange_rss": lambda: [],
            "collect_media_rss": lambda: [],
            "collect_government_rss": lambda: [],
            "collect_newsdata_breaking_business_news": unittest.mock.Mock(
                side_effect=RuntimeError("provider unavailable")
            ),
            "collect_marketaux_news": unittest.mock.Mock(return_value=[]),
        }
        exec(compile(ast.Module(body=[NODE], type_ignores=[]), "stock-intel.py", "exec"), namespace)
        result = namespace["collect_daily_batch_news"]([])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["title"], "Existing RSS headline")


if __name__ == "__main__":
    unittest.main()
