import ast
import logging
import os
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rss_cache import fetch_feed


SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
CONSTANTS = {
    "GOVERNMENT_RSS_FEEDS",
    "GOVERNMENT_SECTOR_KEYWORDS",
    "GOVERNMENT_MACRO_KEYWORDS",
    "DAILY_MARKET_CONTEXT_TERMS",
}
FUNCTION_NAMES = {
    "_xml_local_name",
    "_xml_element_text",
    "_government_feed_text",
    "_extract_government_feed_items",
    "_classify_government_article",
    "collect_government_rss",
    "_daily_article_search_text",
    "_daily_has_sector_match",
    "_daily_has_market_context",
}
NODES = [
    node for node in TREE.body
    if (
        isinstance(node, ast.FunctionDef) and node.name in FUNCTION_NAMES
    ) or (
        isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id in CONSTANTS for target in node.targets)
    )
]

TEST_CACHE = tempfile.TemporaryDirectory(prefix="stock-intel-gov-rss-test-")
os.environ["RSS_CACHE_DB"] = str(Path(TEST_CACHE.name) / "rss.sqlite3")
NAMESPACE = {
    "re": re,
    "ET": ET,
    "logging": logging,
    "requests": SimpleNamespace(get=Mock()),
    "fetch_feed": fetch_feed,
}
exec(compile(ast.Module(body=NODES, type_ignores=[]), "stock-intel.py", "exec"), NAMESPACE)


class GovernmentRssTests(unittest.TestCase):
    def test_parse_rss_and_atom_items_with_provenance(self):
        rss = ET.fromstring(
            b"""<rss><channel><item><title>RBI announces policy decision</title>
            <link>https://rbi.org.in/press/1</link>
            <pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate>
            <description>Policy rate and liquidity update</description>
            </item></channel></rss>"""
        )
        items = NAMESPACE["_extract_government_feed_items"](
            rss, "RBI Press Releases", "https://rbi.org.in/rss.xml"
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["link"], "https://rbi.org.in/press/1")
        self.assertEqual(items[0]["source_type"], "official_government")
        self.assertEqual(items[0]["provider"], "government_rss")

        atom = ET.fromstring(
            b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
            <title>SEBI order published</title>
            <link rel="alternate" href="/order/2"/>
            <updated>2026-12-29T10:00:00+05:30</updated>
            <summary>Capital-market compliance order</summary>
            </entry></feed>"""
        )
        atom_items = NAMESPACE["_extract_government_feed_items"](
            atom, "SEBI Press Releases", "https://www.sebi.gov.in/rss.xml"
        )
        self.assertEqual(len(atom_items), 1)
        self.assertEqual(atom_items[0]["link"], "https://www.sebi.gov.in/order/2")
        self.assertIn("SEBI", atom_items[0]["source"])

    def test_rbi_macro_event_gets_banking_and_monetary_policy_hints(self):
        article = {
            "source": "RBI Press Releases",
            "title": "Reserve Bank changes repo rate after monetary policy review",
            "description": "Policy rate and systemic liquidity decision",
        }
        result = NAMESPACE["_classify_government_article"](article)
        self.assertIn("Banking", result["sector_hint_tags"])
        self.assertIn("MONETARY_POLICY", result["macro_event_tags"])

    def test_sebi_announcement_gets_capital_market_hint(self):
        article = {
            "source": "SEBI Press Releases, Circulars and Orders",
            "title": "New market intermediary compliance circular",
            "description": "Mutual fund and broker rules",
        }
        result = NAMESPACE["_classify_government_article"](article)
        self.assertIn("Capital Markets", result["sector_hint_tags"])

    def test_pib_energy_announcement_gets_power_and_renewable_tags(self):
        article = {
            "source": "PIB All-India Press Releases",
            "title": "Government approves new solar power and green hydrogen projects",
            "description": "Renewable energy generation capacity will expand",
        }
        result = NAMESPACE["_classify_government_article"](article)
        self.assertIn("Power", result["sector_hint_tags"])
        self.assertIn("Renewable Energy", result["sector_hint_tags"])

    def test_official_sector_hint_matches_specific_stock_sector(self):
        matcher = NAMESPACE["_daily_has_sector_match"]
        self.assertTrue(matcher(
            {"Sector": "Financial Services - Banks", "Industry": "Private Banks"},
            {"sector_hint_tags": ["Banking"], "title": "RBI policy"},
        ))
        self.assertTrue(matcher(
            {"Sector": "Energy - Renewable", "Industry": "Solar Power"},
            {"sector_hint_tags": ["Renewable Energy"], "title": "PIB project"},
        ))
        self.assertFalse(matcher(
            {"Sector": "Industrials - Chemicals", "Industry": "Specialty Chemicals"},
            {"sector_hint_tags": ["Banking"], "title": "RBI policy"},
        ))

    def test_macro_event_tags_are_detected_as_market_context(self):
        article = {
            "title": "Official government release",
            "macro_event_tags": ["MONETARY_POLICY", "INFLATION"],
        }
        self.assertTrue(NAMESPACE["_daily_has_market_context"](article))

    def test_collector_uses_shared_cache_and_records_official_feed_source(self):
        xml = b"""<rss><channel><item><title>RBI interest rate release</title>
        <link>https://rbi.org.in/press/123</link>
        <pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate>
        <description>Monetary policy update</description></item></channel></rss>"""
        response = Mock()
        response.status_code = 200
        response.content = xml
        response.headers = {"ETag": '"gov-v1"'}
        response.raise_for_status.return_value = None
        fake_requests = SimpleNamespace(get=Mock(return_value=response))
        globals_patch = {
            "requests": fake_requests,
            "GOVERNMENT_RSS_FEEDS": {
                "RBI Press Releases": "https://rbi.org.in/pressreleases_rss.xml"
            },
        }
        with patch.dict(NAMESPACE, globals_patch):
            items = NAMESPACE["collect_government_rss"]()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["source"], "RBI Press Releases")
        self.assertIn("MONETARY_POLICY", items[0]["macro_event_tags"])
        self.assertEqual(fake_requests.get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
