import unittest

from gdelt_direct import (
    MAX_RESULTS,
    build_gdelt_params,
    normalize_gdelt_payload,
)


class GdeltDirectTests(unittest.TestCase):
    def test_query_is_india_filtered_bounded_and_recent(self):
        params = build_gdelt_params()
        self.assertIn("sourcecountry:india", params["query"])
        self.assertEqual(params["mode"], "ArtList")
        self.assertEqual(params["format"], "json")
        self.assertEqual(params["timespan"], "7d")
        self.assertEqual(params["maxrecords"], MAX_RESULTS)
        self.assertLessEqual(params["maxrecords"], 10)

    def test_normalizes_valid_articles_and_marks_direct_title_matches(self):
        payload = {
            "articles": [
                {
                    "title": "Reliance Industries announces quarterly results",
                    "url": "https://example.in/news/1",
                    "domain": "example.in",
                    "sourcecountry": "India",
                    "language": "English",
                    "seendate": "20261229T100000Z",
                },
                {
                    "title": "India market outlook",
                    "url": "https://example.in/news/2",
                    "domain": "example.in",
                    "seendate": "20261229T090000Z",
                },
            ],
        }
        result = normalize_gdelt_payload(payload)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["title_match"], "direct")
        self.assertEqual(result[1]["title_match"], "context_candidate")

    def test_drops_invalid_rows_and_caps_result_count(self):
        payload = {"articles": [
            {"title": "no URL", "seendate": "20261229T100000Z"},
            {"title": "unsafe URL", "url": "http://example.in/a", "seendate": "20261229T100000Z"},
            *[
                {
                    "title": f"Article {i}",
                    "url": f"https://example.in/{i}",
                    "seendate": "20261229T100000Z",
                }
                for i in range(MAX_RESULTS + 5)
            ],
        ]}
        result = normalize_gdelt_payload(payload)
        self.assertEqual(len(result), MAX_RESULTS - 2)
        self.assertLessEqual(len(result), MAX_RESULTS)

    def test_rejects_invalid_payload_shapes(self):
        with self.assertRaises(ValueError):
            normalize_gdelt_payload([])
        with self.assertRaises(ValueError):
            normalize_gdelt_payload({"articles": {}})


if __name__ == "__main__":
    unittest.main()
