import ast
import logging
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import tempfile
import os

from rss_cache import fetch_feed

_TEST_RSS_CACHE = tempfile.TemporaryDirectory(prefix="stock-intel-mint-rss-test-")
os.environ["RSS_CACHE_DB"] = str(Path(_TEST_RSS_CACHE.name) / "rss.sqlite3")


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


class MintRssEndpointTests(unittest.TestCase):
    def test_uses_current_official_mint_feed_urls_and_parses_articles(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.content = b"""<?xml version="1.0"?>
        <rss><channel><item>
          <title>Example Indian company disclosure</title>
          <link>https://www.livemint.com/example-story</link>
          <pubDate>Thu, 24 Dec 2026 08:00:00 GMT</pubDate>
        </item></channel></rss>"""

        requests = SimpleNamespace(get=Mock(return_value=response))
        namespace = {
            "requests": requests,
            "ET": ET,
            "logging": logging,
            "fetch_feed": fetch_feed,
        }
        collect = load_function("collect_media_rss", namespace)

        articles = collect()

        called_urls = [call.args[0] for call in requests.get.call_args_list]
        self.assertIn("https://www.livemint.com/rss/markets", called_urls)
        self.assertIn("https://www.livemint.com/rss/companies", called_urls)
        self.assertIn("https://www.livemint.com/rss/industry", called_urls)
        self.assertNotIn("https://www.livemint.com/rss/marketsRSS", called_urls)
        self.assertNotIn("https://www.livemint.com/rss/companiesRSS", called_urls)
        self.assertNotIn("https://www.livemint.com/rss/industryRSS", called_urls)
        self.assertEqual(len(articles), 6)
        self.assertEqual(
            sum(1 for article in articles if article["source"].startswith("Mint")),
            3
        )
        self.assertTrue(all(article["link"].endswith("example-story") for article in articles))


if __name__ == "__main__":
    unittest.main()
