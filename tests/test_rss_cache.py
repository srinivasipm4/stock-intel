import tempfile
import unittest
from pathlib import Path

import requests

from rss_cache import (
    FeedCacheMiss,
    cache_stats,
    canonicalize_url,
    deduplicate_articles,
    fetch_feed,
)


class FakeResponse:
    def __init__(self, status_code, content=b"", headers=None, url="https://example.test/feed"):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}
        self.url = url

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append({
            "url": url,
            "headers": dict(headers or {}),
            "params": params,
            "timeout": timeout,
        })
        return self.responses.pop(0)


class SharedRssCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cache_path = Path(self.temp.name) / "rss.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

    def test_first_200_stores_body_etag_and_last_modified(self):
        session = FakeSession([
            FakeResponse(
                200,
                b"<rss><channel><item><title>Item</title></item></channel></rss>",
                {"ETag": '"feed-v1"', "Last-Modified": "Tue, 29 Dec 2026 08:00:00 GMT"},
            )
        ])
        response = fetch_feed(
            session, "test-feed", "https://example.test/rss",
            cache_path=self.cache_path,
        )
        self.assertEqual(response.content, b"<rss><channel><item><title>Item</title></item></channel></rss>")
        self.assertFalse(response.from_cache)
        self.assertEqual(cache_stats(self.cache_path)["feeds"], 1)

    def test_304_reuses_body_and_sends_conditional_headers(self):
        body = b"<rss><channel><title>Cached</title></channel></rss>"
        session = FakeSession([
            FakeResponse(200, body, {"ETag": '"abc"', "Last-Modified": "Tue, 29 Dec 2026 08:00:00 GMT"}),
            FakeResponse(304, b"", {}),
        ])
        first = fetch_feed(session, "test-feed", "https://example.test/rss", cache_path=self.cache_path)
        second = fetch_feed(session, "test-feed", "https://example.test/rss", cache_path=self.cache_path)

        self.assertEqual(first.content, second.content)
        self.assertTrue(second.from_cache)
        self.assertTrue(second.not_modified)
        self.assertEqual(session.calls[1]["headers"]["If-None-Match"], '"abc"')
        self.assertEqual(
            session.calls[1]["headers"]["If-Modified-Since"],
            "Tue, 29 Dec 2026 08:00:00 GMT",
        )

    def test_304_without_cached_representation_fails_closed(self):
        session = FakeSession([FakeResponse(304)])
        with self.assertRaises(FeedCacheMiss):
            fetch_feed(session, "missing-feed", "https://example.test/rss", cache_path=self.cache_path)

    def test_http_429_is_not_retried_or_treated_as_cached_success(self):
        session = FakeSession([FakeResponse(429)])
        response = fetch_feed(
            session, "limited-feed", "https://example.test/rss",
            cache_path=self.cache_path,
        )
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(response.status_code, 429)
        with self.assertRaises(requests.HTTPError):
            response.raise_for_status()
        self.assertEqual(cache_stats(self.cache_path)["feeds"], 0)

    def test_url_canonicalization_removes_tracking_and_fragment(self):
        self.assertEqual(
            canonicalize_url("HTTPS://Example.test:443/story/?utm_source=x&id=7&fbclid=abc#section"),
            "https://example.test/story?id=7",
        )

    def test_url_canonicalization_rejects_credentials_and_non_http_schemes(self):
        self.assertEqual(canonicalize_url("https://user:pass@example.test/story"), "")
        self.assertEqual(canonicalize_url("javascript:alert(1)"), "")

    def test_duplicate_articles_merge_source_provenance(self):
        items = [
            {"title": "RBI policy update", "link": "https://example.test/story?utm_source=feed", "source": "RBI"},
            {
                "title": "RBI policy update",
                "link": "https://example.test/story",
                "source": "PIB",
                "provider": "feedparser",
                "summary": "Official announcement summary",
            },
        ]
        result = deduplicate_articles(items)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_names"], ["PIB", "RBI"])
        self.assertEqual(result[0]["providers"], ["feedparser"])
        self.assertEqual(result[0]["summary"], "Official announcement summary")
        self.assertEqual(result[0]["link"], items[0]["link"])

    def test_distinct_query_parameters_do_not_share_cache(self):
        session = FakeSession([
            FakeResponse(200, b"q=one", {"ETag": '"one"'}),
            FakeResponse(200, b"q=two", {"ETag": '"two"'}),
        ])
        one = fetch_feed(
            session, "search", "https://example.test/rss",
            params={"q": "one"}, cache_path=self.cache_path,
        )
        two = fetch_feed(
            session, "search", "https://example.test/rss",
            params={"q": "two"}, cache_path=self.cache_path,
        )
        self.assertNotEqual(one.content, two.content)
        self.assertEqual(cache_stats(self.cache_path)["feeds"], 2)


if __name__ == "__main__":
    unittest.main()
