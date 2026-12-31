import unittest
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from newsdata_latest import (
    MAX_REQUESTS_PER_RUN,
    MAX_RESULTS_FREE,
    NEWSDATA_LATEST_URL,
    fetch_latest_business_news,
    normalize_latest_business_articles,
    _newsdata_v2_from_date,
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


def v2_article(**overrides):
    row = {
        "id": "a1",
        "title": "Indian company announces major business investment",
        "url": "https://publisher.example/story",
        "source": {"name": "Publisher", "url": "https://publisher.example"},
        "published_at": "2026-12-30T12:00:00+05:30",
        "meta_description": "A business update in India.",
        "country": ["india"],
        "language": "english",
        "category": ["business"],
        "datatype": "news",
        "ai": {
            "tag": ["banking"],
            "sentiment": {"label": "positive"},
        },
        "duplicate": False,
    }
    aliases = {
        "article_id": "id",
        "link": "url",
        "pubDate": "published_at",
        "description": "meta_description",
    }
    for key in list(overrides):
        if key in aliases:
            row[aliases[key]] = overrides.pop(key)
        elif key == "source_name":
            row["source"] = {"name": overrides.pop(key), "url": "https://publisher.example"}
        elif key == "ai_tag":
            row["ai"] = {"tag": overrides.pop(key), "sentiment": {"label": "positive"}}
        elif key == "sentiment":
            row["ai"] = {"tag": ["banking"], "sentiment": {"label": overrides.pop(key)}}
    row.update(overrides)
    return row


def response(payload, status=200):
    result = Mock()
    result.status_code = status
    result.json.return_value = payload
    result.text = ""
    return result


class NewsDataLatestNormalizationTests(unittest.TestCase):
    def test_accepts_only_india_english_business_news_in_free_delay_window(self):
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": [
                article(), article(article_id="a2", country=["us"]),
                article(article_id="a3", language=["hindi"]),
                article(article_id="a4", category=["sports"]),
                article(article_id="a5", datatype="blog"),
                article(article_id="a6", pubDate="2026-12-27 10:00:00"),
            ]}, now=NOW
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider"], "NewsData.io")
        self.assertTrue(rows[0]["breaking_news"])
        self.assertEqual(counts["rejected_metadata"], 4)
        self.assertEqual(counts["rejected_date"], 1)

    def test_v2_fields_normalize_nested_source_ai_and_12h_delay_window(self):
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": [
                v2_article(
                    id="v2-article",
                    published_at="2026-12-28T10:00:00+05:30",
                    meta_description="V2 metadata description.",
                )
            ]},
            now=NOW,
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider_article_id"], "v2-article")
        self.assertEqual(rows[0]["source"], "Publisher")
        self.assertEqual(rows[0]["description"], "V2 metadata description.")
        self.assertEqual(rows[0]["sentiment"], "positive")
        self.assertEqual(rows[0]["ai_tag"], ["banking"])
        self.assertEqual(counts["accepted"], 1)

    def test_v2_from_date_is_stable_and_utc_for_the_ist_daily_run(self):
        self.assertEqual(_newsdata_v2_from_date(NOW), "2026-12-27 21:40:00")

    def test_deduplicates_by_provider_id_and_normalized_url_fallback(self):
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": [
                article(), article(article_id="a1", link="https://publisher.example/other"),
                article(article_id="", link="https://publisher.example/no-id"),
                article(article_id="", link="https://publisher.example/no-id#fragment"),
            ]}, now=NOW
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(counts["rejected_duplicate"], 2)

    def test_rejects_provider_duplicates_and_non_market_tags(self):
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": [
                article(article_id="dup", duplicate=True),
                article(article_id="movie", ai_tag=["movies", "awards and recognitions"]),
                article(article_id="valid", ai_tag=["financial markets"]),
            ]}, now=NOW
        )
        self.assertEqual([row["provider_article_id"] for row in rows], ["valid"])
        self.assertEqual(counts["rejected_provider_duplicate"], 1)
        self.assertEqual(counts["rejected_irrelevant_tag"], 1)

    def test_rejects_missing_metadata_and_bad_urls(self):
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": [
                {"title": "No metadata", "link": "https://publisher.example/a"},
                article(link="http://publisher.example/insecure"),
            ]}, now=NOW
        )
        self.assertEqual(rows, [])
        self.assertEqual(counts["rejected_metadata"], 1)
        self.assertEqual(counts["rejected_invalid"], 1)

    def test_caps_each_free_page_at_ten_articles(self):
        results = [article(article_id=f"a{i}", link=f"https://publisher.example/{i}")
                   for i in range(MAX_RESULTS_FREE + 4)]
        rows, counts = normalize_latest_business_articles(
            {"status": "success", "results": results}, now=NOW
        )
        self.assertEqual(len(rows), MAX_RESULTS_FREE)
        self.assertEqual(counts["received"], MAX_RESULTS_FREE + 4)

    def test_rejects_invalid_payload_shape(self):
        with self.assertRaises(ValueError):
            normalize_latest_business_articles([], now=NOW)
        with self.assertRaises(ValueError):
            normalize_latest_business_articles({"status": "error", "results": []}, now=NOW)


class NewsDataPaginationTests(unittest.TestCase):
    def test_fetches_multiple_pages_until_next_page_is_absent(self):
        page1 = {"status": "success", "total_results": 23,
                 "results": [v2_article(article_id=f"p1-{i}", link=f"https://p.example/1/{i}") for i in range(10)],
                 "next_page": "opaque-page-2"}
        page2 = {"status": "success", "total_results": 23,
                 "results": [v2_article(article_id=f"p2-{i}", link=f"https://p.example/2/{i}") for i in range(10)],
                 "next_page": "opaque-page-3"}
        page3 = {"status": "success", "total_results": 23,
                 "results": [v2_article(article_id="p3-1", link="https://p.example/3/1")]}
        session = SimpleNamespace(get=Mock(side_effect=[
            response(page1), response(page2), response(page3)
        ]))
        report = fetch_latest_business_news("test-key", session=session, now=NOW, request_interval_seconds=0)
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(report["request_count"], 3)
        self.assertEqual(report["credits_used"], 3)
        self.assertEqual(report["article_count"], 21)
        self.assertEqual(report["stop_reason"], "no_more_pages")
        self.assertEqual(session.get.call_args_list[1].kwargs["params"]["page"], "opaque-page-2")
        self.assertEqual(session.get.call_args_list[2].kwargs["params"]["page"], "opaque-page-3")
        for call in session.get.call_args_list:
            self.assertEqual(call.args[0], NEWSDATA_LATEST_URL)
            self.assertEqual(call.kwargs["params"]["size"], 10)
            self.assertEqual(call.kwargs["params"]["category"], "business")
            self.assertEqual(call.kwargs["params"]["country"], "in")
            self.assertEqual(call.kwargs["params"]["language"], "en")
            self.assertEqual(call.kwargs["params"]["datatype"], "news")
            self.assertEqual(call.kwargs["params"]["timezone"], "Asia/Kolkata")
            self.assertEqual(call.kwargs["params"]["sort"], "pubdatedesc")
            self.assertEqual(call.kwargs["params"]["remove_duplicate"], "1")
            self.assertEqual(call.kwargs["params"]["from_date"], _newsdata_v2_from_date(NOW))
            self.assertNotIn("apikey", call.kwargs["params"])
            self.assertEqual(call.kwargs["headers"]["X-ACCESS-KEY"], "test-key")

    def test_deduplicates_across_pages(self):
        page1 = {"status": "success", "results": [v2_article(article_id="same")],
                 "next_page": "page-2"}
        page2 = {"status": "success", "results": [
            v2_article(article_id="same", link="https://publisher.example/another"),
            v2_article(article_id="new", link="https://publisher.example/new"),
        ]}
        session = SimpleNamespace(get=Mock(side_effect=[response(page1), response(page2)]))
        report = fetch_latest_business_news("test-key", session=session, now=NOW, request_interval_seconds=0)
        self.assertEqual(report["article_count"], 2)
        self.assertEqual(report["counters"]["rejected_duplicate"], 1)

    def test_caps_at_two_hundred_daily_requests_and_reports_credit_use(self):
        pages = []
        for index in range(MAX_REQUESTS_PER_RUN):
            pages.append(response({
                "status": "success",
                "results": [v2_article(article_id=f"id-{index}", link=f"https://p.example/{index}")],
                "next_page": f"token-{index + 1}",
            }))
        session = SimpleNamespace(get=Mock(side_effect=pages))
        report = fetch_latest_business_news("test-key", session=session, now=NOW, request_interval_seconds=0)
        self.assertEqual(session.get.call_count, MAX_REQUESTS_PER_RUN)
        self.assertEqual(report["credits_used"], 200)
        self.assertEqual(report["stop_reason"], "request_budget_reached")
        self.assertEqual(report["request_budget"], 200)

    def test_stops_without_retry_on_rate_limit_and_preserves_partial_results(self):
        page1 = {"status": "success", "results": [v2_article()], "next_page": "page-2"}
        session = SimpleNamespace(get=Mock(side_effect=[
            response(page1), response({"status": "error", "results": {"code": "RateLimit"}}, status=429)
        ]))
        report = fetch_latest_business_news("test-key", session=session, now=NOW, request_interval_seconds=0)
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(report["request_status"], "partial_success")
        self.assertEqual(report["stop_reason"], "rate_limited_no_retry")
        self.assertEqual(report["article_count"], 1)
        self.assertEqual(report["http_status"], 429)

    def test_rate_limit_checkpoint_is_not_retried_on_same_day(self):
        import tempfile

        first_page = {
            "status": "success",
            "results": [v2_article()],
            "next_page": "page-after-first",
        }
        rate_limited = response(
            {"status": "error", "results": {"code": "RateLimit"}},
            status=429,
        )
        with tempfile.TemporaryDirectory() as tmp:
            checkpoint = Path(tmp) / "newsdata-checkpoint.json"
            first_session = SimpleNamespace(
                get=Mock(side_effect=[response(first_page), rate_limited])
            )
            first = fetch_latest_business_news(
                "test-key",
                session=first_session,
                now=NOW,
                request_interval_seconds=0,
                checkpoint_path=checkpoint,
                checkpoint_every_pages=1,
            )
            self.assertEqual(first["request_status"], "partial_success")
            self.assertEqual(first["stop_reason"], "rate_limited_no_retry")
            self.assertEqual(first["article_count"], 1)
            self.assertEqual(first["checkpoint_status"], "rate_limited_no_retry")

            same_day_session = SimpleNamespace(get=Mock())
            same_day = fetch_latest_business_news(
                "test-key",
                session=same_day_session,
                now=NOW,
                request_interval_seconds=0,
                checkpoint_path=checkpoint,
            )
            same_day_session.get.assert_not_called()
            self.assertEqual(same_day["request_status"], "partial_success")
            self.assertEqual(same_day["stop_reason"], "rate_limited_no_retry")
            self.assertEqual(same_day["requests_this_invocation"], 0)
            self.assertEqual(same_day["article_count"], 1)

            next_day_session = SimpleNamespace(
                get=Mock(return_value=response({
                    "status": "success",
                    "results": [v2_article(article_id="next-day")],
                }))
            )
            next_day = fetch_latest_business_news(
                "test-key",
                session=next_day_session,
                now=NOW.replace(day=31),
                request_interval_seconds=0,
                checkpoint_path=checkpoint,
            )
            self.assertEqual(next_day_session.get.call_count, 1)
            self.assertEqual(next_day["request_count"], 1)
            self.assertEqual(next_day["stop_reason"], "no_more_pages")

    def test_mainwatchlist_daily_collector_wires_newsdata_adapter(self):
        source = Path("stock-intel.py").read_text(encoding="utf-8")
        self.assertIn("def collect_newsdata_breaking_business_news(", source)
        self.assertIn("fetch_latest_business_news(", source)
        self.assertIn('globals().get("collect_newsdata_breaking_business_news")', source)
        self.assertIn("collectors.append(newsdata_collector)", source)

    def test_live_probe_reserves_shared_newsdata_credit_before_provider_call(self):
        source = Path("newsdata_latest_live_probe.py").read_text(encoding="utf-8")
        self.assertIn('"type": "provider_usage_reserve"', source)
        self.assertIn('"provider": "NewsData.io"', source)
        self.assertIn('"purpose": "MAINWATCHLIST_DAILY"', source)
        self.assertIn("before_request=reserve_newsdata_credit", source)

    def test_stops_on_repeated_pagination_token(self):
        page = {"status": "success", "results": [v2_article()], "next_page": "same-token"}
        session = SimpleNamespace(get=Mock(side_effect=[
            response(page), response(page)
        ]))
        report = fetch_latest_business_news("test-key", session=session, now=NOW, request_interval_seconds=0)
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(report["stop_reason"], "repeated_page_token")

    def test_single_page_probe_can_be_requested_explicitly(self):
        session = SimpleNamespace(get=Mock(return_value=response({
            "status": "success", "results": [v2_article()], "next_page": "more"
        })))
        report = fetch_latest_business_news("test-key", session=session, now=NOW, max_requests=1, request_interval_seconds=0)
        self.assertEqual(session.get.call_count, 1)
        self.assertEqual(report["stop_reason"], "request_budget_reached")

    def test_zero_eligible_articles_is_not_a_coverage_pass(self):
        session = SimpleNamespace(get=Mock(return_value=response({
            "status": "success", "total_results": 0, "results": []
        })))
        report = fetch_latest_business_news("test-key", session=session, now=NOW, request_interval_seconds=0)
        self.assertEqual(report["request_status"], "success")
        self.assertEqual(report["coverage_status"], "no_eligible_articles")

    def test_missing_key_skips_without_network_request(self):
        session = SimpleNamespace(get=Mock())
        report = fetch_latest_business_news("", session=session, now=NOW)
        session.get.assert_not_called()
        self.assertEqual(report["request_status"], "skipped_no_api_key")


    def test_paces_each_request_and_resumes_from_same_day_checkpoint(self):
        import tempfile
        from pathlib import Path

        clock = {"now": 0.0}
        sleeps = []

        def monotonic():
            return clock["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            clock["now"] += seconds

        pages = [
            response({"status": "success", "results": [v2_article(article_id=f"p{i}", link=f"https://p.example/{i}")], "next_page": f"token-{i}"})
            for i in range(1, 3)
        ]
        pages.append(response({"status": "success", "results": [v2_article(article_id="p3", link="https://p.example/3")]}))
        session = SimpleNamespace(get=Mock(side_effect=pages))

        with tempfile.TemporaryDirectory() as tmp:
            checkpoint = Path(tmp) / "newsdata-checkpoint.json"
            first = fetch_latest_business_news(
                "test-key", session=session, now=NOW, max_requests=2,
                request_interval_seconds=32, sleep_fn=sleep,
                monotonic_fn=monotonic, checkpoint_path=checkpoint,
                checkpoint_every_pages=1,
            )
            self.assertEqual(first["stop_reason"], "request_budget_reached")
            self.assertEqual(first["checkpoint_status"], "incomplete")
            self.assertEqual(first["article_count"], 2)
            self.assertEqual(sleeps, [32.0])

            second_session = SimpleNamespace(get=Mock(return_value=pages[2]))
            second = fetch_latest_business_news(
                "test-key", session=second_session, now=NOW, max_requests=3,
                request_interval_seconds=0, checkpoint_path=checkpoint,
            )
            self.assertEqual(second_session.get.call_count, 1)
            self.assertEqual(second["request_count"], 3)
            self.assertEqual(second["credits_used_this_invocation"], 1)
            self.assertEqual(second["article_count"], 3)
            self.assertEqual(second["checkpoint_status"], "complete")

            third_session = SimpleNamespace(get=Mock())
            third = fetch_latest_business_news(
                "test-key", session=third_session, now=NOW,
                checkpoint_path=checkpoint,
            )
            third_session.get.assert_not_called()
            self.assertEqual(third["stop_reason"], "reused_completed_checkpoint")
            self.assertEqual(third["article_count"], 3)

    def test_fails_closed_when_daily_credit_reservation_is_unavailable(self):
        session = SimpleNamespace(get=Mock())
        report = fetch_latest_business_news(
            "test-key", session=session, now=NOW, request_interval_seconds=0,
            before_request=lambda: False,
        )
        session.get.assert_not_called()
        self.assertEqual(report["request_status"], "request_failed_no_retry")
        self.assertEqual(report["stop_reason"], "provider_daily_credit_budget_reached")


if __name__ == "__main__":
    unittest.main()
