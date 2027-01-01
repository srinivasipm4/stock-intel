import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from newsdata_free import (
    MAX_QUERY_CHARS,
    MAX_RESULTS,
    NewsDataQuotaLedger,
    NewsDataRunGuard,
    QuotaExceeded,
    build_query_groups,
    normalize_newsdata_payload,
    search_newsdata_once,
)

IST = ZoneInfo("Asia/Kolkata")


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {
            "status": "success", "totalResults": 0, "results": []
        }

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected extra HTTP request")
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def payload(*articles, total=None):
    return {
        "status": "success",
        "totalResults": len(articles) if total is None else total,
        "results": list(articles),
    }


def article(title, url="https://publisher.example/story", **extra):
    return {
        "article_id": "article-1",
        "title": title,
        "link": url,
        "source_name": "Example Publisher",
        "pubDate": "2026-12-30 05:00:00",
        "description": "",
        **extra,
    }


class NewsDataAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = NewsDataQuotaLedger(Path(self.temp.name) / "quota.sqlite3")
        self.now = datetime(2026, 12, 30, 17, 0, tzinfo=IST)

    def tearDown(self):
        self.ledger.close()
        self.temp.cleanup()

    def test_query_groups_cover_every_unique_company_once_and_obey_100_chars(self):
        companies = [
            "Reliance Industries", "Tata Motors", "State Bank of India",
            "Bajaj Finance", "Larsen & Toubro", "Hindustan Unilever",
            "Reliance Industries",
        ]
        groups = build_query_groups(companies)
        joined = " ".join(groups)
        self.assertTrue(groups)
        self.assertTrue(all(len(item) <= MAX_QUERY_CHARS for item in groups))
        for name in set(companies):
            self.assertEqual(joined.casefold().count(name.casefold()), 1)

    def test_long_universe_is_split_without_dropping_any_phrase(self):
        companies = [f"Company {i:03d} Holdings and Industries" for i in range(250)]
        groups = build_query_groups(companies)
        joined = " ".join(groups).casefold()
        self.assertGreater(len(groups), 10)
        self.assertTrue(all(len(item) <= MAX_QUERY_CHARS for item in groups))
        for name in companies:
            self.assertEqual(joined.count(name.casefold()), 1)

    def test_query_builder_rejects_invalid_or_oversized_single_phrase(self):
        with self.assertRaises(ValueError):
            build_query_groups(["AB"])
        with self.assertRaises(ValueError):
            build_query_groups(["A very long company name " * 10])

    def test_normalizer_marks_only_exact_company_phrase_as_direct_candidate(self):
        rows = normalize_newsdata_payload(payload(
            article("Reliance Industries announces a new project"),
            article("Reliance on foreign funds grows", "https://publisher.example/market"),
        ), ["Reliance Industries"])
        self.assertEqual(rows[0]["match_type"], "direct_candidate")
        self.assertEqual(rows[0]["matched_company_terms"], ["Reliance Industries"])
        self.assertEqual(rows[1]["match_type"], "context_candidate")

    def test_normalizer_drops_invalid_urls_and_missing_publication_dates(self):
        rows = normalize_newsdata_payload(payload(
            article("Reliance Industries", "http://publisher.example/no-https"),
            article("Reliance Industries", "javascript:alert(1)"),
            {"title": "Reliance Industries no date", "link": "https://publisher.example/no-date"},
            article("Reliance Industries", "https://user:pass@publisher.example/private"),
        ), ["Reliance Industries"])
        self.assertEqual(rows, [])

    def test_normalizer_caps_articles_at_free_plan_maximum(self):
        rows = normalize_newsdata_payload(payload(*[
            article(f"Reliance Industries update {i}", f"https://publisher.example/{i}")
            for i in range(MAX_RESULTS + 5)
        ]), ["Reliance Industries"])
        self.assertEqual(len(rows), MAX_RESULTS)

    def test_missing_key_makes_no_request(self):
        session = FakeSession([])
        result = search_newsdata_once(
            ["Reliance Industries"], session=session, api_key="", ledger=self.ledger,
            now=self.now,
        )
        self.assertEqual(result["request_status"], "skipped_no_api_key")
        self.assertEqual(session.calls, [])
        self.assertFalse(result["sheets_accessed"])
        self.assertFalse(result["telegram_accessed"])

    def test_every_query_group_is_sent_when_budget_allows(self):
        names = [
            "Alpha Holdings International Financial Services Group",
            "Beta Industrial Manufacturing and Infrastructure Corporation",
            "Gamma Consumer Products and Technology Holdings Limited",
            "Delta Energy Engineering and Logistics Industries",
        ]
        groups = build_query_groups(names)
        session = FakeSession([FakeResponse() for _ in groups])
        guard = NewsDataRunGuard(max_requests=len(groups))
        result = search_newsdata_once(
            names, session=session, api_key="secret-test-value", ledger=self.ledger,
            run_guard=guard, max_requests=len(groups), now=self.now,
        )
        self.assertEqual(len(session.calls), len(groups))
        self.assertEqual(result["groups_attempted"], len(groups))
        self.assertEqual(result["groups_skipped"], 0)
        self.assertEqual(result["request_status"], "success")
        sent_queries = [call[1]["params"]["q"] for call in session.calls]
        for group in groups:
            self.assertIn(group, sent_queries)

    def test_successful_http_200_with_zero_articles_is_not_a_coverage_pass(self):
        session = FakeSession([FakeResponse(200, payload(total=0))])
        result = search_newsdata_once(
            ["Reliance Industries"], session=session, api_key="secret",
            ledger=self.ledger, now=self.now,
        )
        self.assertEqual(result["request_status"], "success")
        self.assertEqual(result["coverage_status"], "no_results")
        self.assertEqual(result["article_count"], 0)
        self.assertEqual(result["direct_candidate_count"], 0)

    def test_http_200_articles_without_direct_match_is_separate_from_direct_coverage(self):
        session = FakeSession([FakeResponse(200, payload(
            article("India markets gain on foreign fund inflows")
        ))])
        result = search_newsdata_once(
            ["Reliance Industries"], session=session, api_key="secret",
            ledger=self.ledger, now=self.now,
        )
        self.assertEqual(result["request_status"], "success")
        self.assertEqual(result["coverage_status"], "articles_without_direct_company_match")

    def test_direct_match_is_counted_as_coverage(self):
        session = FakeSession([FakeResponse(200, payload(
            article("Reliance Industries reports quarterly results")
        ))])
        result = search_newsdata_once(
            ["Reliance Industries"], session=session, api_key="secret",
            ledger=self.ledger, now=self.now,
        )
        self.assertEqual(result["coverage_status"], "direct_company_candidates")
        self.assertEqual(result["direct_candidate_count"], 1)

    def test_country_filter_can_be_omitted_for_publisher_scope_comparison(self):
        session = FakeSession([FakeResponse(), FakeResponse()])
        guard = NewsDataRunGuard(max_requests=2)
        search_newsdata_once(
            ["Reliance Industries"], session=session, api_key="secret",
            ledger=self.ledger, run_guard=guard, country="in", now=self.now,
        )
        search_newsdata_once(
            ["Reliance Industries"], session=session, api_key="secret",
            ledger=self.ledger, run_guard=guard, country=None, now=self.now,
        )
        self.assertEqual(session.calls[0][1]["params"]["country"], "in")
        self.assertNotIn("country", session.calls[1][1]["params"])

    def test_free_request_uses_header_auth_ten_results_and_no_paid_timeframe(self):
        session = FakeSession([FakeResponse()])
        result = search_newsdata_once(
            ["Reliance Industries"], session=session, api_key="test-secret",
            ledger=self.ledger, now=self.now,
        )
        _, kwargs = session.calls[0]
        self.assertEqual(kwargs["headers"]["X-ACCESS-KEY"], "test-secret")
        self.assertNotIn("test-secret", str(result))
        self.assertEqual(kwargs["params"]["size"], MAX_RESULTS)
        self.assertNotIn("timeframe", kwargs["params"])
        self.assertEqual(result["request_count"], 1)
        self.assertEqual(result["retries"], 0)

    def test_429_opens_shared_run_breaker_and_never_retries_or_queries_next_group(self):
        session = FakeSession([FakeResponse(429)])
        guard = NewsDataRunGuard(max_requests=5)
        result = search_newsdata_once(
            ["Alpha Corporation", "Beta Enterprises", "Gamma Holdings"],
            session=session, api_key="secret", ledger=self.ledger,
            run_guard=guard, max_requests=5, now=self.now,
        )
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(result["request_status"], "rate_limited_no_retry")
        self.assertEqual(result["retries"], 0)
        self.assertTrue(guard.disabled)

    def test_403_stops_following_group_and_records_no_retry(self):
        session = FakeSession([FakeResponse(403), FakeResponse()])
        guard = NewsDataRunGuard(max_requests=5)
        result = search_newsdata_once(
            ["Alpha Corporation", "Beta Enterprises"], session=session,
            api_key="secret", ledger=self.ledger, run_guard=guard,
            max_requests=5, now=self.now,
        )
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(result["request_status"], "request_failed_no_retry")
        self.assertTrue(guard.disabled)

    def test_invalid_json_stops_and_does_not_retry(self):
        session = FakeSession([FakeResponse(200, ValueError("bad json")), FakeResponse()])
        result = search_newsdata_once(
            ["Reliance Industries"], session=session, api_key="secret",
            ledger=self.ledger, now=self.now,
        )
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(result["request_status"], "invalid_json_no_retry")

    def test_cache_hit_avoids_second_request_and_second_credit(self):
        first = FakeSession([FakeResponse(200, payload(
            article("Reliance Industries update")
        ))])
        second = FakeSession([])
        a = search_newsdata_once(
            ["Reliance Industries"], session=first, api_key="secret",
            ledger=self.ledger, now=self.now,
        )
        b = search_newsdata_once(
            ["Reliance Industries"], session=second, api_key="secret",
            ledger=self.ledger, now=self.now,
        )
        self.assertEqual(len(first.calls), 1)
        self.assertEqual(second.calls, [])
        self.assertEqual(a["article_count"], b["article_count"])
        self.assertEqual(b["request_status"], "success_from_cache")
        self.assertEqual(self.ledger.usage(now=self.now)["daily_used"], 1)

    def test_duplicate_articles_across_groups_are_merged_by_canonical_url(self):
        names = [
            "Reliance Industries",
            "Reliance Industries Group Holdings and Financial Services Corporation",
        ]
        shared = article("Reliance Industries results", "https://publisher.example/story?utm_source=x")
        session = FakeSession([
            FakeResponse(200, payload(shared)),
            FakeResponse(200, payload(article(
                "Reliance Industries results", "https://publisher.example/story"
            ))),
        ])
        result = search_newsdata_once(
            names, session=session, api_key="secret", ledger=self.ledger,
            run_guard=NewsDataRunGuard(max_requests=2), max_requests=2, now=self.now,
        )
        self.assertEqual(result["article_count"], 1)
        self.assertEqual(result["direct_candidate_count"], 1)

    def test_daily_and_rolling_quotas_are_enforced(self):
        day_ledger = NewsDataQuotaLedger(
            Path(self.temp.name) / "daily.sqlite3", daily_limit=2, rolling_limit=10
        )
        self.addCleanup(day_ledger.close)
        day_ledger.reserve(now=self.now)
        day_ledger.reserve(now=self.now)
        with self.assertRaises(QuotaExceeded):
            day_ledger.reserve(now=self.now)

        rate_ledger = NewsDataQuotaLedger(
            Path(self.temp.name) / "rate.sqlite3", daily_limit=10, rolling_limit=2
        )
        self.addCleanup(rate_ledger.close)
        rate_ledger.reserve(now=self.now)
        rate_ledger.reserve(now=self.now)
        with self.assertRaises(QuotaExceeded):
            rate_ledger.reserve(now=self.now)

    def test_ledger_day_window_uses_india_local_date_and_resets_at_midnight(self):
        before = datetime(2026, 12, 30, 23, 59, tzinfo=IST)
        after = datetime(2026, 12, 31, 0, 1, tzinfo=IST)
        self.ledger.reserve(now=before)
        self.assertEqual(self.ledger.usage(now=before)["daily_used"], 1)
        self.assertEqual(self.ledger.usage(now=after)["daily_used"], 0)

    def test_cache_expiry_forces_new_outbound_request(self):
        first = FakeSession([FakeResponse()])
        second = FakeSession([FakeResponse()])
        search_newsdata_once(
            ["Reliance Industries"], session=first, api_key="secret",
            ledger=self.ledger, now=self.now, cache_ttl_seconds=60,
        )
        later = datetime(2026, 12, 30, 17, 2, tzinfo=IST)
        result = search_newsdata_once(
            ["Reliance Industries"], session=second, api_key="secret",
            ledger=self.ledger, now=later,
        )
        self.assertEqual(len(second.calls), 1)
        self.assertEqual(result["request_count"], 1)


if __name__ == "__main__":
    unittest.main()
