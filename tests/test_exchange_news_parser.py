import ast
import re
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
import xml.etree.ElementTree as ET
from pathlib import Path
import os
import tempfile

from rss_cache import fetch_feed, canonicalize_url
from market_calendar import is_market_trading_day

_TEST_RSS_CACHE = tempfile.TemporaryDirectory(prefix="stock-intel-rss-test-")
os.environ["RSS_CACHE_DB"] = str(Path(_TEST_RSS_CACHE.name) / "rss.sqlite3")


SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
HELPERS = [
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name in {"_normalise_stock_code", "analyze_stock_drop", "_xml_local_name", "_xml_element_text", "_extract_exchange_feed_items", "select_watchlist_context", "format_volume_context", "format_context_article", "format_stock_context", "_daily_article_search_text", "_daily_company_match_score", "_daily_has_sector_match", "_daily_has_market_context", "get_daily_stock_news", "is_excluded_from_news", "_exchange_issuer_conflicts", "match_news_to_stock", "calculate_volume_metrics", "collect_exchange_rss", "canonicalize_news_url", "parse_news_datetime", "update_watchlist_alert_with_analysis", "_disable_ai_provider", "_ai_provider_is_disabled", "_record_ai_provider_failure", "_get_ai_error_status_code", "_get_ai_retry_after_seconds", "_call_ai_with_retries"}
]
MARKET_PATTERN_NODE = next(
    node for node in TREE.body
    if isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id == "MARKET_CONTEXT_PATTERN" for target in node.targets)
)
GEMINI_QUOTA_NODE = next(
    node for node in TREE.body
    if isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id == "GEMINI_QUOTA_EXHAUSTED" for target in node.targets)
)
HELPERS.append(GEMINI_QUOTA_NODE)
for config_name in ("AI_RETRYABLE_STATUS_CODES", "AI_MAX_RETRY_ATTEMPTS", "AI_MAX_RETRY_DELAY_SECONDS", "AI_PROVIDER_DISABLED"):
    config_node = next(
        node for node in TREE.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == config_name for target in node.targets)
    )
    HELPERS.append(config_node)
HELPERS.append(MARKET_PATTERN_NODE)
DAILY_MARKET_TERMS_NODE = next(
    node for node in TREE.body
    if isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id == "DAILY_MARKET_CONTEXT_TERMS" for target in node.targets)
)
HELPERS.append(DAILY_MARKET_TERMS_NODE)
GOOGLE_NEWS_QUERY_NODE = next(
    node for node in TREE.body
    if isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id == "GOOGLE_NEWS_QUERY" for target in node.targets)
)
HELPERS.append(GOOGLE_NEWS_QUERY_NODE)
NSE_RSS_FALLBACKS_NODE = next(
    node for node in TREE.body
    if isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id == "NSE_RSS_FALLBACKS" for target in node.targets)
)
HELPERS.append(NSE_RSS_FALLBACKS_NODE)
for config_name in ("NSE_RSS_FEEDS", "BSE_RSS_FEEDS"):
    config_node = next(
        node for node in TREE.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == config_name for target in node.targets)
    )
    HELPERS.append(config_node)

MARKET_HOURS_NODE = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef) and node.name == "is_market_hours"
)
HELPERS.append(MARKET_HOURS_NODE)
THRESHOLDS_NODE = next(
    node for node in TREE.body
    if isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id == "THRESHOLDS" for target in node.targets)
)
HELPERS.append(THRESHOLDS_NODE)
import logging
import requests
NAMESPACE = {
    "re": re, "logging": logging, "requests": requests, "GEMINI_QUOTA_EXHAUSTED": False, "AI_PROVIDER_DISABLED": {},
    "datetime": __import__("datetime").datetime,
    "IST": __import__("zoneinfo").ZoneInfo("Asia/Kolkata"),
    "time": __import__("time"),
    "ET": ET, "parsedate_to_datetime": __import__("email.utils", fromlist=["parsedate_to_datetime"]).parsedate_to_datetime,
    "fetch_feed": fetch_feed, "canonicalize_url": canonicalize_url,
    "is_market_trading_day": is_market_trading_day,
}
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

    def test_nse_rss_image_is_not_counted_and_issuer_is_extracted(self):
        xml = """<rss version="2.0"><channel>
        <title>NSE Announcements</title>
        <image><title>Latest Announcements</title><url>https://nse.test</url>
        <link>https://nse.test</link></image>
        <item><title>Shrem InvIT</title><link>https://nse.test/announcement.pdf</link>
        <description>Shrem InvIT has informed the Exchange about Postal Ballot Notice</description>
        <pubDate>22-Dec-2026 16:08:18</pubDate></item>
        </channel></rss>"""
        items = extract(ET.fromstring(xml), "NSE Corporate Announcements")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Shrem InvIT")
        self.assertEqual(items[0]["published"], "22-Dec-2026 16:08:18")
        self.assertIn("Shrem InvIT", items[0]["company_names"])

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

    def test_nse_company_title_is_used_when_description_is_generic(self):
        xml = """<rss><channel><item>
        <title>Subex Limited</title>
        <link>https://nse.test/SUBEXLTD.pdf</link>
        <description>Disclosure Under Regulation 7(2) of SEBI regulations</description>
        <pubDate>22-Dec-2026 16:12:18</pubDate>
        </item></channel></rss>"""
        items = extract(ET.fromstring(xml), "NSE Announcements")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["company_names"], ["Subex Limited"])
        self.assertEqual(items[0]["published"], "22-Dec-2026 16:12:18")

    def test_bse_title_with_scrip_code_yields_company_name(self):
        xml = """<rss><channel><item>
        <title>Valplast Technologies Ltd (544565)</title>
        <link>https://bse.test/announcement.pdf</link>
        <scripcode>544565</scripcode>
        <description>Corporate identification number update</description>
        <pubDate>22-Dec-2026 16:11:31</pubDate>
        </item></channel></rss>"""
        items = extract(ET.fromstring(xml), "BSE Announcements")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["company_names"], ["Valplast Technologies Ltd"])
        self.assertEqual(items[0]["security_codes"], ["544565"])

    def test_bse_company_and_scrip_code_are_extracted_from_title(self):
        xml = """<rss><channel><item>
        <title>Gail (India) Ltd (532155) - EX Date : 22 Dec, 2026</title>
        <link>https://bse.test/corporate-action</link>
        <description>SEGMENT : EQUITY | PURPOSE : Interim Dividend</description>
        </item></channel></rss>"""
        items = extract(ET.fromstring(xml), "BSE Corporate Actions")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["company_names"], ["Gail (India) Ltd"])
        self.assertEqual(items[0]["security_codes"], ["532155"])

    def test_nse_corporate_action_issuer_extracted_before_event_label(self):
        xml = """<rss><channel><item>
        <title>GAIL (India) Limited - Ex-Date: 22-Dec-2026</title>
        <link>https://nse.test/corporate-filings-actions</link>
        <description>SERIES:EQ | PURPOSE:INTERIM DIVIDEND - RS 5 PER SHARE</description>
        <pubDate>22-Dec-2026 03:12:26</pubDate>
        </item></channel></rss>"""
        items = extract(ET.fromstring(xml), "NSE Corporate Actions")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["company_names"], ["GAIL (India) Limited"])

    def test_empty_or_unrecognized_feed_returns_no_records(self):
        xml = "<rss><channel><title>Feed title only</title></channel></rss>"
        self.assertEqual(extract(ET.fromstring(xml), "Empty Feed"), [])


class WatchlistAnalysisWithoutNewsTests(unittest.TestCase):
    def test_no_matched_news_still_calls_ai_with_price_and_volume_context(self):
        generated_prompts = []

        def generate_content(**kwargs):
            generated_prompts.append(kwargs["contents"])
            return SimpleNamespace(
                text=(
                    "NEWS SCAN: No verified catalyst found.\\n"
                    "PRICE/VOLUME CONTEXT: Price fell while volume increased.\\n"
                    "ASSESSMENT: The cause remains unverified."
                )
            )

        fake_genai = SimpleNamespace(
            types=SimpleNamespace(HttpOptions=lambda **kwargs: kwargs),
            Client=lambda **kwargs: SimpleNamespace(
                models=SimpleNamespace(generate_content=generate_content)
            )
        )

        with patch.dict(NAMESPACE, {
            "os": SimpleNamespace(
                getenv=lambda key, default=None: (
                    "test-key" if key == "GEMINI_API_KEY" else default
                )
            ),
            "genai": fake_genai,
            "_call_ai_with_retries": lambda provider, callback: callback()
        }):
            result = NAMESPACE["analyze_stock_drop"](
                "ABC Bank", "NSE:ABCBANK", "ABC Bank Limited", "",
                -5.2, [], include_watchlist_context=True,
                volume_metrics={
                    "day_volume_change": 35.0,
                    "average_multiple": 2.1
                },
                sector="Private Banks",
                weekly_change=-8.7
            )

        self.assertIn("PRICE/VOLUME CONTEXT", result)
        self.assertEqual(len(generated_prompts), 1)
        self.assertIn("No relevant company-specific", generated_prompts[0])
        self.assertIn("Today's price change: -5.20%", generated_prompts[0])
        self.assertIn("Additional weekly price change: -8.70%", generated_prompts[0])
        self.assertIn("Private Banks", generated_prompts[0])
        self.assertIn("2.10x", generated_prompts[0])

class VolumeContextCompatibilityTests(unittest.TestCase):
    def test_volume_tuple_from_calculator_is_formatted_correctly(self):
        result = NAMESPACE["format_volume_context"]((-44.1, 0.10))
        self.assertIn("-44.1%", result)
        self.assertIn("0.10x", result)

    def test_missing_volume_tuple_is_reported_as_unavailable(self):
        result = NAMESPACE["format_volume_context"]((None, None))
        self.assertIn("unavailable", result)


class TelegramWatchlistMessageUpdateTests(unittest.TestCase):
    def setUp(self):
        self.original = (
            "🚨 INDIAN STOCK PRICE ALERT\\n\\n"
            "Stock: ABC Bank\\n"
            "📰 AI NEWS ANALYSIS\\n"
            "Analysis pending. This alert was triggered by the "
            "Watchlist price threshold; no cause has been verified."
        )
        self.placeholder = (
            "Analysis pending. This alert was triggered by the "
            "Watchlist price threshold; no cause has been verified."
        )
        self.update = NAMESPACE["update_watchlist_alert_with_analysis"]

    def test_ai_result_edits_original_message_id_exactly_once(self):
        edit = Mock(return_value=True)
        clean = Mock(side_effect=lambda value: value.strip())
        with patch.dict(NAMESPACE, {
            "edit_telegram_message": edit,
            "clean_stock_analysis_output": clean
        }):
            result = self.update(
                2468, self.original, self.placeholder,
                "Possible sector pressure; no verified company cause.",
                "ABC Bank", "NSE:ABCBANK"
            )

        self.assertTrue(result)
        edit.assert_called_once_with(
            2468,
            self.original.replace(
                self.placeholder,
                "Possible sector pressure; no verified company cause.",
                1
            )
        )
        self.assertNotIn(self.placeholder, edit.call_args.args[1])

    def test_empty_ai_result_edits_same_message_with_safe_fallback(self):
        edit = Mock(return_value=True)
        with patch.dict(NAMESPACE, {
            "edit_telegram_message": edit,
            "clean_stock_analysis_output": lambda value: value
        }):
            result = self.update(
                2468, self.original, self.placeholder,
                "", "ABC Bank", "NSE:ABCBANK"
            )

        self.assertTrue(result)
        edit.assert_called_once()
        self.assertEqual(edit.call_args.args[0], 2468)
        self.assertIn("AI analysis unavailable", edit.call_args.args[1])
        self.assertIn("no cause has been verified", edit.call_args.args[1])

    def test_long_ai_analysis_is_trimmed_to_telegram_message_limit(self):
        edit = Mock(return_value=True)
        with patch.dict(NAMESPACE, {
            "edit_telegram_message": edit,
            "clean_stock_analysis_output": lambda value: value
        }):
            result = self.update(
                2468, self.original, self.placeholder,
                "A" * 10000, "ABC Bank", "NSE:ABCBANK"
            )

        self.assertTrue(result)
        updated_message = edit.call_args.args[1]
        self.assertLessEqual(len(updated_message), 3900)
        self.assertTrue(updated_message.endswith("..."))

    def test_edit_failure_does_not_send_a_second_message(self):
        edit = Mock(side_effect=RuntimeError("Telegram edit failed"))
        send = Mock()
        with patch.dict(NAMESPACE, {
            "edit_telegram_message": edit,
            "send_telegram_message": send,
            "clean_stock_analysis_output": lambda value: value
        }):
            result = self.update(
                2468, self.original, self.placeholder,
                "Evidence-based assessment.", "ABC Bank", "NSE:ABCBANK"
            )

        self.assertFalse(result)
        edit.assert_called_once()
        send.assert_not_called()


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


select_watchlist_context = NAMESPACE["select_watchlist_context"]


class WatchlistContextSelectionTests(unittest.TestCase):
    def setUp(self):
        self.stock = {
            "STOCK": "ABC Bank", "COMPANY": "ABC Bank Limited",
            "CODE": "NSE:ABCBANK", "ALIASES": "ABC Bank",
            "Sector": "Financial Services - Banking"
        }

    def test_direct_company_news_is_prioritised_and_labelled(self):
        articles = [
            {"title": "RBI changes banking policy", "link": "https://x.test/rbi"},
            {"title": "ABC Bank wins major project", "link": "https://x.test/abc"}
        ]
        selected = select_watchlist_context(self.stock, articles)
        self.assertEqual(selected[0]["watchlist_relevance"], "DIRECT_COMPANY")
        self.assertEqual(selected[0]["link"], "https://x.test/abc")

    def test_sector_article_is_context_not_company_news(self):
        articles = [{"title": "Banking sector faces tighter liquidity", "link": "https://x.test/sector"}]
        selected = select_watchlist_context(self.stock, articles)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["watchlist_relevance"], "RELATED_SECTOR")

    def test_market_article_is_labelled_as_market_wide_context(self):
        articles = [{"title": "Nifty falls as foreign investors sell shares", "link": "https://x.test/market"}]
        selected = select_watchlist_context(self.stock, articles)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["watchlist_relevance"], "MARKET_WIDE")

    def test_sector_article_is_not_matched_without_sector_data(self):
        stock = {**self.stock, "Sector": ""}
        articles = [{"title": "Banking sector faces tighter liquidity", "link": "https://x.test/sector"}]
        self.assertEqual(select_watchlist_context(stock, articles), [])

    def test_broad_parent_sector_does_not_match_specific_subsector_stock(self):
        articles = [{
            "title": "Financial Services firms report stronger earnings",
            "link": "https://x.test/parent-sector"
        }]
        self.assertEqual(select_watchlist_context(self.stock, articles), [])

    def test_exchange_name_alone_is_not_market_wide_context(self):
        articles = [{
            "title": "Company disclosure filed with NSE",
            "link": "https://x.test/exchange"
        }]
        self.assertEqual(select_watchlist_context(self.stock, articles), [])

    def test_ticker_in_url_alone_is_not_direct_company_evidence(self):
        articles = [{
            "title": "General market update",
            "link": "https://news.example.com/ABCBANK"
        }]
        self.assertEqual(select_watchlist_context(self.stock, articles), [])

    def test_irrelevant_article_is_excluded(self):
        articles = [{"title": "New movie released this Friday", "link": "https://x.test/movie"}]
        self.assertEqual(select_watchlist_context(self.stock, articles), [])


format_volume_context = NAMESPACE["format_volume_context"]


class VolumeContextFormattingTests(unittest.TestCase):
    def test_available_volume_metrics_are_formatted(self):
        result = format_volume_context({
            "day_volume_change": -78.0, "average_multiple": 0.47
        })
        self.assertIn("-78.0%", result)
        self.assertIn("0.47x", result)
        self.assertIn("supporting indicators only", result)

    def test_missing_volume_metrics_are_reported_as_unavailable(self):
        result = format_volume_context({})
        self.assertIn("previous session: unavailable", result)
        self.assertIn("20-session average: unavailable", result)

    
class PromptContextFormattingTests(unittest.TestCase):
    def test_watchlist_relevance_labels_are_preserved(self):
        result = NAMESPACE["format_context_article"]({
            "title": "Banking sector faces tighter liquidity",
            "watchlist_relevance": "RELATED_SECTOR",
            "watchlist_relevance_score": 45,
            "watchlist_relevance_reason": "Matches the recorded sub-sector."
        })
        self.assertIn("Relevance category: RELATED_SECTOR", result)
        self.assertIn("Relevance score: 45", result)
        self.assertIn("Why included: Matches the recorded sub-sector.", result)
        self.assertIn("\n", result)
        self.assertNotIn("\\n", result)

    def test_daily_relevance_labels_take_precedence(self):
        result = NAMESPACE["format_context_article"]({
            "title": "ABC Bank reports results",
            "daily_relevance": "DIRECT_COMPANY",
            "daily_relevance_score": 100,
            "daily_relevance_reason": "Issuer name is present.",
            "watchlist_relevance": "RELATED_SECTOR"
        })
        self.assertIn("Relevance category: DIRECT_COMPANY", result)
        self.assertIn("Relevance score: 100", result)
        self.assertIn("Why included: Issuer name is present.", result)
        self.assertIn("\n", result)
        self.assertNotIn("\\n", result)

    
class StockPromptInputTests(unittest.TestCase):
    def test_sector_and_real_volume_metrics_are_in_prompt_context(self):
        result = NAMESPACE["format_stock_context"](
            "Financial Services - Banking",
            {"day_volume_change": -78.0, "average_multiple": 0.47},
            daily_change=-2.35,
            weekly_change=-20.40
        )
        self.assertIn("Sector / industry: Financial Services - Banking", result)
        self.assertIn("Additional daily price change: -2.35%", result)
        self.assertIn("Additional weekly price change: -20.40%", result)
        self.assertIn("Volume change versus previous session: -78.0%", result)
        self.assertIn("20-session average: 0.47x", result)
        self.assertIn("\n", result)
        self.assertNotIn("\\n", result)

    
class DailyRelevanceScoringTests(unittest.TestCase):
    def setUp(self):
        self.stock = {
            "STOCK": "ABC Bank",
            "COMPANY": "ABC Bank Limited",
            "CODE": "NSE:ABCBANK",
            "ALIASES": "ABC Financial"
        }
        self.score = NAMESPACE["_daily_company_match_score"]

    def test_exact_company_identity_scores_highest(self):
        self.assertEqual(
            self.score(self.stock, {"title": "ABC Bank wins a large contract"}),
            100
        )

    def test_exchange_issuer_metadata_confirms_direct_match(self):
        article = {
            "title": "Company disclosure uploaded",
            "company_names": ["ABC Bank Limited"],
            "security_codes": ["ABCBANK"]
        }
        self.assertEqual(self.score(self.stock, article), 100)

    def test_conflicting_exchange_issuer_metadata_rejects_ticker_match(self):
        stock = {
            "STOCK": "MTAR Technologies",
            "COMPANY": "MTAR Technologies Limited",
            "CODE": "NSE:MTARTECH",
            "ALIASES": ""
        }
        article = {
            "title": "Exchange announcement uploaded",
            "security_codes": ["MTARTECH"],
            "company_names": ["Relaxo Footwears Limited"]
        }
        self.assertEqual(self.score(stock, article), 0)

    def test_watchlist_matcher_rejects_conflicting_exchange_issuer(self):
        stock = {
            "STOCK": "MTAR Technologies",
            "COMPANY": "MTAR Technologies Limited",
            "CODE": "NSE:MTARTECH",
            "ALIASES": "",
            "Sector": ""
        }
        article = {
            "title": "Exchange announcement uploaded",
            "security_codes": ["MTARTECH"],
            "company_names": ["Relaxo Footwears Limited"]
        }
        self.assertEqual(NAMESPACE["match_news_to_stock"](stock, [article]), [])

    def test_watchlist_matcher_uses_common_relevance_scale(self):
        matcher = NAMESPACE["match_news_to_stock"]
        direct = matcher(
            self.stock,
            [{"title": "ABC Bank wins a major order"}]
        )
        self.assertEqual(direct[0][0], 100)

        ticker_stock = {**self.stock, "COMPANY": "Other Legal Name"}
        ticker = matcher(
            ticker_stock,
            [{"title": "Exchange disclosure uploaded", "entities": ["ABCBANK"]}]
        )
        self.assertEqual(ticker[0][0], 90)

        sector_stock = {
            **self.stock,
            "STOCK": "Unknown",
            "COMPANY": "Unknown Limited",
            "ALIASES": "",
            "Sector": "Financial Services - Banking"
        }
        sector = matcher(
            sector_stock,
            [{"title": "Banking sector faces tighter liquidity"}]
        )
        self.assertEqual(sector[0][0], 45)

    def test_watchlist_matcher_does_not_match_ticker_in_url_only(self):
        stock = {
            "STOCK": "ABC Bank",
            "COMPANY": "ABC Bank Limited",
            "CODE": "NSE:ABCBANK",
            "ALIASES": "",
            "Sector": ""
        }
        article = {
            "title": "General market update",
            "link": "https://news.example.com/ABCBANK"
        }
        self.assertEqual(NAMESPACE["match_news_to_stock"](stock, [article]), [])

    def test_watchlist_matcher_ignores_broad_parent_sector(self):
        matcher = NAMESPACE["match_news_to_stock"]
        self.assertEqual(
            matcher(
                {**self.stock, "Sector": "Financial Services - Banking"},
                [{"title": "Financial Services firms report stronger earnings"}]
            ),
            []
        )

    def test_distinctive_company_terms_can_match_when_full_name_is_absent(self):
        stock = {
            "STOCK": "Narayana Hrudayalaya",
            "COMPANY": "Narayana Hrudayalaya Limited",
            "CODE": "NSE:NH",
            "ALIASES": ""
        }
        article = {"title": "Narayana announces Hrudayalaya hospital expansion"}
        self.assertEqual(self.score(stock, article), 70)

    def test_generic_sector_word_alone_is_not_a_direct_company_match(self):
        article = {"title": "Banking sector liquidity improves"}
        self.assertEqual(self.score(self.stock, article), 0)

    
class DailyContextCategoryScoreTests(unittest.TestCase):
    def setUp(self):
        self.stock = {
            "STOCK": "ABC Bank",
            "COMPANY": "ABC Bank Limited",
            "CODE": "NSE:ABCBANK",
            "ALIASES": "ABC Financial",
            "Sector": "Financial Services - Banking"
        }

    def test_sector_context_has_lower_score_than_direct_company(self):
        selected = NAMESPACE["get_daily_stock_news"](
            self.stock,
            [{"title": "Banking sector faces tighter liquidity"}]
        )
        self.assertEqual(selected[0]["daily_relevance"], "RELATED_SECTOR")
        self.assertEqual(selected[0]["daily_relevance_score"], 45)

    def test_market_context_has_lower_score_than_sector(self):
        selected = NAMESPACE["get_daily_stock_news"](
            self.stock,
            [{"title": "RBI announces new monetary policy decision"}]
        )
        self.assertEqual(selected[0]["daily_relevance"], "MARKET_WIDE")
        self.assertEqual(selected[0]["daily_relevance_score"], 25)

    def test_irrelevant_article_is_not_assigned_a_relevance_score(self):
        selected = NAMESPACE["get_daily_stock_news"](
            self.stock,
            [{"title": "New film releases this weekend"}]
        )
        self.assertEqual(selected, [])

    
class ExchangeCollectorFallbackTests(unittest.TestCase):
    def test_empty_bse_announcements_snapshot_is_retried_once(self):
        fake_requests = SimpleNamespace(
            HTTPError=type("HTTPError", (Exception,), {}),
            RequestException=type("RequestException", (Exception,), {}),
            get=Mock()
        )
        empty = Mock()
        empty.raise_for_status.return_value = None
        empty.content = b"<rss><channel><title>BSE Latest Announcements</title></channel></rss>"
        populated = Mock()
        populated.raise_for_status.return_value = None
        populated.content = (
            b"<rss><channel><item><title>ABC Limited (500123)</title>"
            b"<link>https://bse.test/abc</link>"
            b"<description>ABC Limited disclosure</description>"
            b"</item></channel></rss>"
        )
        test_globals = {
            "NSE_RSS_FEEDS": {},
            "BSE_RSS_FEEDS": {
                "BSE Corporate Announcements":
                    "https://www.bseindia.com/data/xml/announcements.aspx"
            },
            "NSE_RSS_FALLBACKS": {},
            "requests": fake_requests
        }
        with patch.dict(NAMESPACE, test_globals), \
             patch.object(fake_requests, "get", side_effect=[empty, populated]) as get_mock, \
             patch.object(NAMESPACE["time"], "sleep") as sleep_mock:
            result = NAMESPACE["collect_exchange_rss"]()

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["company_names"], ["ABC Limited"])
        self.assertEqual(result[0]["security_codes"], ["500123"])
        self.assertEqual(get_mock.call_count, 2)
        self.assertEqual(sleep_mock.call_count, 1)

    def test_truncated_primary_nse_feed_uses_archive_fallback(self):
        fake_requests = SimpleNamespace(
            HTTPError=type("HTTPError", (Exception,), {}),
            RequestException=type("RequestException", (Exception,), {}),
            get=Mock()
        )

        broken = Mock()
        broken.raise_for_status.return_value = None
        broken.content = b"<rss><channel><item>"
        good = Mock()
        good.raise_for_status.return_value = None
        good.content = (
            b"<rss><channel><item><title>ABC Limited</title>"
            b"<link>https://nse.test/abc</link>"
            b"<description>ABC Limited has informed the Exchange</description>"
            b"</item></channel></rss>"
        )

        test_globals = {
            "NSE_RSS_FEEDS": {
                "NSE Corporate Announcements":
                    "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"
            },
            "BSE_RSS_FEEDS": {},
            "NSE_RSS_FALLBACKS": {
                "NSE Corporate Announcements":
                    "https://archives.nseindia.com/content/RSS/Online_announcements.xml"
            },
            "requests": fake_requests
        }
        with patch.dict(NAMESPACE, test_globals), \
             patch.object(fake_requests, "get", side_effect=[broken, broken, good]) as get_mock, \
             patch.object(NAMESPACE["time"], "sleep") as sleep_mock:
            result = NAMESPACE["collect_exchange_rss"]()

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["company_names"], ["ABC Limited"])
        self.assertEqual(get_mock.call_count, 3)
        self.assertIn("nsearchives.nseindia.com", get_mock.call_args_list[0].args[0])
        self.assertIn("nsearchives.nseindia.com", get_mock.call_args_list[1].args[0])
        self.assertIn("archives.nseindia.com", get_mock.call_args_list[2].args[0])
        self.assertEqual(sleep_mock.call_count, 1)


class GoogleNewsQueryWindowTests(unittest.TestCase):
    def test_google_news_query_covers_seven_day_watchlist_window(self):
        self.assertIn("when:7d", NAMESPACE["GOOGLE_NEWS_QUERY"])

    def test_nse_announcements_has_alternate_archive_fallback(self):
        self.assertEqual(
            NAMESPACE["NSE_RSS_FALLBACKS"]["NSE Corporate Announcements"],
            "https://archives.nseindia.com/content/RSS/Online_announcements.xml"
        )

    
class AlertSafetyRegressionTests(unittest.TestCase):
    def test_market_hours_gate_boundaries(self):
        check = NAMESPACE["is_market_hours"]
        self.assertTrue(check(datetime.fromisoformat("2026-12-22T09:00:00+05:30")))
        self.assertTrue(check(datetime.fromisoformat("2026-12-22T09:15:00+05:30")))
        self.assertFalse(check(datetime.fromisoformat("2026-12-22T08:59:00+05:30")) )
        self.assertTrue(check(datetime.fromisoformat("2026-12-22T15:29:00+05:30")))
        self.assertFalse(check(datetime.fromisoformat("2026-12-22T15:30:00+05:30")))
        self.assertTrue(check(datetime.fromisoformat("2026-12-22T09:14:00+05:30")) )
        self.assertFalse(check(datetime.fromisoformat("2026-12-26T10:00:00+05:30")))

    def test_negative_price_thresholds_remain_separate(self):
        self.assertEqual(
            NAMESPACE["THRESHOLDS"],
            [(-2.0, "-2%"), (-5.0, "-5%"), (-10.0, "-10%")]
        )

    def test_regular_monitor_skips_nse_bse_holidays(self):
        check = NAMESPACE["is_market_hours"]
        self.assertFalse(check(datetime.fromisoformat("2027-01-26T10:00:00+05:30")))
        self.assertFalse(check(datetime.fromisoformat("2027-03-10T14:00:00+05:30")))
        self.assertTrue(check(datetime.fromisoformat("2027-01-01T10:00:00+05:30")))

    def test_regular_monitor_fails_closed_for_calendar_year_not_verified(self):
        self.assertFalse(
            NAMESPACE["is_market_hours"](
                datetime.fromisoformat("2028-01-03T10:00:00+05:30")
            )
        )

    
class VolumeCalculationTests(unittest.TestCase):
    def test_latest_volume_and_previous_20_session_average(self):
        rows = [["Date", "CODE", "Volume"]]
        for day in range(1, 22):
            rows.append([f"2026-11-{day:02d}", "NSE:ABC", "100"])
        rows[-1][2] = "50"
        day_change, average_multiple = NAMESPACE["calculate_volume_metrics"](
            rows, "NSE:ABC"
        )
        self.assertAlmostEqual(day_change, -50.0)
        self.assertAlmostEqual(average_multiple, 0.5)

    def test_incomplete_volume_history_returns_unavailable_metrics(self):
        rows = [
            ["Date", "CODE", "Volume"],
            ["2026-12-21", "NSE:ABC", "100"]
        ]
        self.assertEqual(
            NAMESPACE["calculate_volume_metrics"](rows, "NSE:ABC"),
            (None, None)
        )

class CanonicalNewsUrlTests(unittest.TestCase):
    def test_tracking_parameters_and_fragment_do_not_create_duplicates(self):
        canonical = NAMESPACE["canonicalize_news_url"]
        first = canonical("HTTPS://News.Example.com:443/story/?utm_source=google&fbclid=abc#top")
        second = canonical("https://news.example.com/story")
        self.assertEqual(first, second)

    def test_meaningful_query_parameters_are_preserved(self):
        canonical = NAMESPACE["canonicalize_news_url"]
        self.assertNotEqual(
            canonical("https://news.example.com/story?id=101"),
            canonical("https://news.example.com/story?id=102")
        )

    def test_tracking_removal_does_not_strip_other_parameters(self):
        canonical = NAMESPACE["canonicalize_news_url"]
        self.assertEqual(
            canonical("https://news.example.com/story?id=101&utm_medium=rss"),
            "https://news.example.com/story?id=101"
        )

    def test_invalid_and_non_http_urls_are_rejected(self):
        canonical = NAMESPACE["canonicalize_news_url"]
        self.assertEqual(canonical(""), "")
        self.assertEqual(canonical("mailto:news@example.com"), "")
        self.assertEqual(canonical("https://user:pass@news.example.com/story"), "")


class ProductionPublicationDateParserTests(unittest.TestCase):
    def test_rfc_date_with_offset_is_converted_to_ist(self):
        parsed = NAMESPACE["parse_news_datetime"](
            "Mon, 21 Dec 2026 09:00:00 +0000"
        )
        self.assertEqual(parsed.isoformat(), "2026-12-21T14:30:00+05:30")

    def test_iso_z_date_is_supported(self):
        parsed = NAMESPACE["parse_news_datetime"]("2026-12-21T09:00:00Z")
        self.assertEqual(parsed.isoformat(), "2026-12-21T14:30:00+05:30")

    def test_naive_datetime_is_treated_as_ist(self):
        parsed = NAMESPACE["parse_news_datetime"]("2026-12-21T09:00:00")
        self.assertEqual(parsed.isoformat(), "2026-12-21T09:00:00+05:30")

    def test_malformed_and_missing_dates_are_rejected(self):
        parser = NAMESPACE["parse_news_datetime"]
        for value in ("", "not-a-date", "2026-99-99"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parser(value)

class AdditionalNewsSafetyTests(unittest.TestCase):
    def test_watchlist_ai_context_rejects_ticker_with_conflicting_issuer(self):
        stock = {
            "STOCK": "MTAR Technologies",
            "COMPANY": "MTAR Technologies Limited",
            "CODE": "NSE:MTARTECH",
            "ALIASES": "",
            "Sector": ""
        }
        article = {
            "title": "MTARTECH exchange filing uploaded",
            "entities": ["MTARTECH"],
            "security_codes": ["MTARTECH"],
            "company_names": ["Relaxo Footwears Limited"]
        }
        self.assertEqual(
            NAMESPACE["select_watchlist_context"](stock, [article]),
            []
        )

    def test_news_window_includes_exact_boundary_and_excludes_missing_date(self):
        now = datetime.fromisoformat("2026-12-21T12:00:00+05:30")
        boundary = {"published": "2026-12-19T12:00:00+05:30"}
        missing = {"title": "No publication date"}
        check = is_within_news_window
        self.assertTrue(check(boundary, now=now, hours=48))
        self.assertFalse(check(missing, now=now, hours=48))


