import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from newsdata_latest import (
    MAX_RESULTS_FREE,
    NEWSDATA_LATEST_URL,
    fetch_latest_business_news,
    normalize_latest_business_articles,
)

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 30, 17, 0, tzinfo=IST)


def article(**overrides):
    row = {
        "article_id": "a1",
        "title": "Indian company announces major business investment",
        "link": "https://publisher.example/story",
        "source_name": "Publisher",
        "pubDate": "2026-12-30 12:00:00",
        "pubDateTZ": "Asia/Kolkata",
        "description": "A business update in India.",
        "country": ["india"],
        "language": ["english"],
        "category": ["business"],
        "datatype": "news",
        "ai_tag": ["banking"],
        "sentiment": "positive",
        "duplicate": False,
    }
    row.update(overrides)
    return row


class NewsDataLatestNormalizationTests(unittest.TestCase):
    def test_accepts_only_india_english_business_news_in_48h_window(self):
        payload = {"status": "success", "results": [
            article(),
            article(article_id="a2", country=["us"]),
            article(article_id="a3", language=["hindi"]),
            article(article_id="a4", category=["sports"]),
            article(article_id="a5", datatype="blog"),
            article(article_id="a6", pubDate="2026-12-27 10:00:00"),
        ]}
        rows, counts = normalize_latest_business_articles(payload, now=NOW)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider"], "NewsData.io")
        self.assertTrue(rows[0]["breaking_news"])
        self.assertEqual(counts["rejected_metadata"], 4)
        self.assertEqual(counts["rejected_date"], 1)

    def test_deduplicates_by_provider_id_and_normalized_url_fallback(self):
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": [
                article(), article(article_id="a1", link="https://publisher.example/other"),
                article(article_id="", link="https://publisher.example/no-id"),
                article(article_id="", link="https://publisher.example/no-id#fragment"),
            ]},
            now=NOW,
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(counts["rejected_duplicate"], 2)

    def test_rejects_provider_duplicates_and_non_market_entertainment_tags(self):
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": [
                article(article_id="dup", duplicate=True),
                article(article_id="movie", ai_tag=["movies", "awards and recognitions"]),
                article(article_id="valid", ai_tag=["financial markets"]),
            ]},
            now=NOW,
        )
        self.assertEqual([row["provider_article_id"] for row in rows], ["valid"])
        self.assertEqual(counts["rejected_provider_duplicate"], 1)
        self.assertEqual(counts["rejected_irrelevant_tag"], 1)

    def test_rejects_missing_metadata_and_bad_urls(self):
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": [
                {"title": "No metadata", "link": "https://publisher.example/a"},
                article(link="http://publisher.example/insecure"),
            ]},
            now=NOW,
        )
        self.assertEqual(rows, [])
        self.assertEqual(counts["rejected_metadata"], 1)
        self.assertEqual(counts["rejected_invalid"], 1)

    def test_caps_to_free_tier_ten_articles(self):
        results = [
            article(article_id=f"a{i}", link=f"https://publisher.example/{i}")
            for i in range(MAX_RESULTS_FREE + 4)
        ]
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": results}, now=NOW
        )
        self.assertEqual(len(rows), MAX_RESULTS_FREE)
        self.assertEqual(counts["received"], MAX_RESULTS_FREE + 4)

    def test_rejects_invalid_payload_shape(self):
        with self.assertRaises(ValueError):
            normalize_latest_business_articles([], now=NOW)
        with self.assertRaises(ValueError):
            normalize_latest_business_articles(
                {"status": "error", "results": []}, now=NOW
            )

    def test_free_plan_request_uses_latest_endpoint_and_exact_filters_once(self):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "status": "success",
            "totalResults": 1,
            "results": [article()],
        }
        session = SimpleNamespace(get=Mock(return_value=response))
        report = fetch_latest_business_news(
            "test-key", session=session, now=NOW
        )
        session.get.assert_called_once()
        args, kwargs = session.get.call_args
        self.assertEqual(args[0], NEWSDATA_LATEST_URL)
        self.assertEqual(kwargs["params"], {
            "category": "business",
            "country": "in",
            "language": "en",
            "datatype": "news",
            "timezone": "Asia/Kolkata",
            "size": 10,
        })
        self.assertNotIn("test-key", str(kwargs["params"]))
        self.assertEqual(report["request_count"], 1)
        self.assertEqual(report["coverage_status"], "articles_found")
        self.assertFalse(report["sheets_accessed"])
        self.assertFalse(report["telegram_accessed"])

    def test_zero_eligible_articles_is_not_a_coverage_pass(self):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"status": "success", "totalResults": 0, "results": []}
        session = SimpleNamespace(get=Mock(return_value=response))
        report = fetch_latest_business_news("test-key", session=session, now=NOW)
        self.assertEqual(report["request_status"], "success")
        self.assertEqual(report["coverage_status"], "no_eligible_articles")

    def test_missing_key_skips_without_network_request(self):
        session = SimpleNamespace(get=Mock())
        report = fetch_latest_business_news("", session=session, now=NOW)
        session.get.assert_not_called()
        self.assertEqual(report["request_status"], "skipped_no_api_key")


if __name__ == "__main__":
    unittest.main()
