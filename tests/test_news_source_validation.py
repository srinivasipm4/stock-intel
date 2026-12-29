import unittest

from news_source_validation import summarize_newsapi_payload


class NewsSourceValidationTests(unittest.TestCase):
    def test_summarizes_newsapi_without_exposing_article_content(self):
        payload = {
            "status": "ok",
            "totalResults": 2,
            "articles": [
                {
                    "source": {"name": "Publisher A"},
                    "publishedAt": "2026-12-29T10:00:00Z",
                    "title": "Headline should not be returned",
                    "content": "Article body should not be returned",
                },
                {
                    "source": {"name": "Publisher B"},
                    "publishedAt": "2026-12-28T09:00:00Z",
                    "title": "Another headline",
                    "content": "Another body",
                },
            ],
        }
        result = summarize_newsapi_payload(payload)
        self.assertTrue(result["ok"])
        self.assertEqual(result["total_results"], 2)
        self.assertEqual(result["returned_articles"], 2)
        self.assertEqual(result["publisher_count"], 2)
        self.assertNotIn("title", result)
        self.assertNotIn("content", result)

    def test_reports_newsapi_error_codes_without_claiming_success(self):
        result = summarize_newsapi_payload({"status": "error", "code": "apiKeyInvalid"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "apiKeyInvalid")

    def test_empty_success_response_is_valid_but_has_no_article_hits(self):
        result = summarize_newsapi_payload({"status": "ok", "totalResults": 0, "articles": []})
        self.assertTrue(result["ok"])
        self.assertEqual(result["returned_articles"], 0)


if __name__ == "__main__":
    unittest.main()
