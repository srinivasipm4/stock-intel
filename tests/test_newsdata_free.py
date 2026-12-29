import unittest

from newsdata_free import (
    MAX_QUERY_CHARS,
    MAX_RESULTS,
    build_query_groups,
    normalize_newsdata_payload,
)


class NewsDataFreeTests(unittest.TestCase):
    def test_query_groups_respect_free_tier_character_limit(self):
        names = [
            "Reliance Industries", "Tata Motors", "State Bank of India",
            "Bajaj Finance", "Larsen & Toubro", "Hindustan Unilever",
        ]
        groups = build_query_groups(names)
        self.assertGreaterEqual(len(groups), 1)
        self.assertTrue(all(len(query) <= MAX_QUERY_CHARS for query in groups))
        self.assertTrue(all(" OR " in query or query.startswith('("') for query in groups))

    def test_query_builder_rejects_single_name_that_cannot_fit(self):
        with self.assertRaises(ValueError):
            build_query_groups(["A very long company name " * 10])

    def test_normalizes_newsdata_articles_and_marks_direct_candidates(self):
        payload = {
            "status": "success",
            "results": [
                {
                    "article_id": "article-1",
                    "title": "Reliance Industries announces major investment",
                    "link": "https://publisher.example/reliance",
                    "source_name": "Publisher",
                    "pubDate": "2026-12-29 10:00:00",
                    "description": "Reliance Industries update",
                    "country": ["india"],
                    "language": ["english"],
                },
                {
                    "article_id": "article-2",
                    "title": "Indian market outlook",
                    "link": "https://publisher.example/market",
                    "source_name": "Publisher Two",
                    "pubDate": "2026-12-29 09:00:00",
                },
            ],
        }
        rows = normalize_newsdata_payload(payload, ["Reliance Industries"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["match_type"], "direct_candidate")
        self.assertEqual(rows[1]["match_type"], "context_candidate")
        self.assertEqual(rows[0]["provider"], "NewsData.io")

    def test_drops_invalid_rows_and_caps_articles(self):
        payload = {
            "status": "success",
            "results": [
                {"title": "No URL", "pubDate": "2026-12-29"},
                *[
                    {
                        "title": f"Reliance Industries report {i}",
                        "link": f"https://publisher.example/{i}",
                        "pubDate": "2026-12-29",
                    }
                    for i in range(MAX_RESULTS + 4)
                ],
            ],
        }
        rows = normalize_newsdata_payload(payload, ["Reliance Industries"])
        self.assertEqual(len(rows), MAX_RESULTS - 1)
        self.assertLessEqual(len(rows), MAX_RESULTS)
        self.assertTrue(all(row["link"].startswith("https://") for row in rows))

    def test_rejects_wrong_response_shape(self):
        with self.assertRaises(ValueError):
            normalize_newsdata_payload([], ["Reliance Industries"])
        with self.assertRaises(ValueError):
            normalize_newsdata_payload({"status": "error", "results": []}, ["Reliance Industries"])


    def test_free_request_omits_paid_timeframe_and_uses_one_credit(self):
        from newsdata_free import search_newsdata_once

        class FakeResponse:
            status_code = 200
            headers = {"X-API-Limit-Remaining": "199"}

            def json(self):
                return {
                    "status": "success",
                    "totalResults": 1,
                    "results": [{
                        "article_id": "sample-1",
                        "title": "Reliance Industries updates its expansion plan",
                        "link": "https://publisher.example/reliance",
                        "source_name": "Publisher",
                        "pubDate": "2026-12-29 10:00:00",
                    }],
                }

        class FakeSession:
            def __init__(self):
                self.calls = []

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return FakeResponse()

        session = FakeSession()
        report = search_newsdata_once(
            ["Reliance Industries"],
            session=session,
            api_key="test-only-placeholder",
        )
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["request_count"], 1)
        self.assertEqual(len(session.calls), 1)
        params = session.calls[0][1]["params"]
        self.assertNotIn("timeframe", params)
        self.assertEqual(params["size"], MAX_RESULTS)
        self.assertEqual(params["country"], "in")
        self.assertEqual(params["q"], '"Reliance Industries"')


if __name__ == "__main__":
    unittest.main()
