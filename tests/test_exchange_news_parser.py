import ast
import re
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
HELPERS = [
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name in {"_xml_local_name", "_xml_element_text", "_extract_exchange_feed_items"}
]
NAMESPACE = {"re": re}
exec(compile(ast.Module(body=HELPERS, type_ignores=[]), "stock-intel.py", "exec"), NAMESPACE)
extract = NAMESPACE["_extract_exchange_feed_items"]


class ExchangeFeedParserTests(unittest.TestCase):
    def test_rss_items_ignore_channel_title(self):
        xml = """<rss version="2.0"><channel><title>NSE Feed</title>
        <item><title>Company wins major order</title><link>https://nse.test/1</link>
        <pubDate>Mon, 21 Dec 2026 09:00:00 +0530</pubDate>
        <description>ABC Ltd order disclosure</description></item></channel></rss>"""
        items = extract(ET.fromstring(xml), "NSE Corporate Announcements")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Company wins major order")
        self.assertIn("ABC Ltd", items[0]["description"])
        self.assertEqual(items[0]["published"], "Mon, 21 Dec 2026 09:00:00 +0530")

    def test_atom_entry_with_namespace_and_href(self):
        xml = """<feed xmlns="http://www.w3.org/2005/Atom"><title>Feed</title>
        <entry><title>Board meeting outcome</title>
        <link href="https://nse.test/2" rel="alternate"/>
        <updated>2026-12-21T10:00:00+05:30</updated>
        <summary>XYZ Limited board meeting</summary></entry></feed>"""
        items = extract(ET.fromstring(xml), "NSE Board Meetings")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["link"], "https://nse.test/2")
        self.assertIn("XYZ Limited", items[0]["description"])

    def test_bse_tabular_record_retains_company_and_scrip_code(self):
        xml = """<Table><Row><HEADLINE>Financial results approved</HEADLINE>
        <NEWS_DT>2026-12-21</NEWS_DT><SCRIP_CD>500123</SCRIP_CD>
        <SLONGNAME>ABC Industries Limited</SLONGNAME>
        <NSURL>https://bse.test/3</NSURL></Row></Table>"""
        items = extract(ET.fromstring(xml), "BSE Financial Results")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Financial results approved")
        self.assertIn("500123", items[0]["security_codes"])
        self.assertIn("ABC Industries Limited", items[0]["company_names"])
        self.assertEqual(items[0]["link"], "https://bse.test/3")

    def test_empty_or_unrecognized_feed_returns_no_records(self):
        xml = "<rss><channel><title>Feed title only</title></channel></rss>"
        self.assertEqual(extract(ET.fromstring(xml), "Empty Feed"), [])


if __name__ == "__main__":
    unittest.main()


# Extract the production date-window function without importing the full
# monitor (which intentionally requires live service credentials at import).
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def _parse_test_datetime(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


date_function = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "is_within_news_window"
)
date_namespace = {
    "datetime": datetime,
    "timedelta": timedelta,
    "ZoneInfo": ZoneInfo,
    "parse_news_datetime": _parse_test_datetime,
}
exec(
    compile(ast.Module(body=[date_function], type_ignores=[]), "stock-intel.py", "exec"),
    date_namespace
)
is_within_news_window = date_namespace["is_within_news_window"]


class NewsLookbackWindowTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2026-12-21T12:00:00+05:30")

    def test_watchlist_seven_day_window_includes_six_day_article(self):
        article = {"published": "2026-12-15T12:00:00+05:30"}
        self.assertTrue(is_within_news_window(article, now=self.now, hours=168))

    def test_watchlist_seven_day_window_excludes_eight_day_article(self):
        article = {"published": "2026-12-13T12:00:00+05:30"}
        self.assertFalse(is_within_news_window(article, now=self.now, hours=168))

    def test_daily_default_remains_48_hours(self):
        recent = {"published": "2026-12-20T12:00:00+05:30"}
        older = {"published": "2026-12-18T12:00:00+05:30"}
        self.assertTrue(is_within_news_window(recent, now=self.now))
        self.assertFalse(is_within_news_window(older, now=self.now))

    def test_future_article_is_excluded(self):
        article = {"published": "2026-12-22T12:00:00+05:30"}
        self.assertFalse(is_within_news_window(article, now=self.now))
