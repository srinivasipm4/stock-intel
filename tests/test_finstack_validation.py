import unittest

from finstack_validation import (
    ALLOWED_SOURCE_KEYS,
    enforce_source_allowlist,
    route_summary,
)


class FakeFrame:
    def __init__(self, rows):
        self.rows = rows

    def to_dict(self, orient="records"):
        if orient != "records":
            raise ValueError("unsupported orient")
        return list(self.rows)


class FinstackValidationTests(unittest.TestCase):
    def test_allowlist_contains_only_reviewed_permitted_sources(self):
        self.assertEqual(
            ALLOWED_SOURCE_KEYS,
            {"builtin:worldbank", "feedparser", "gdeltdoc"},
        )

    def test_allowlist_accepts_permitted_sources(self):
        enforce_source_allowlist(["builtin:worldbank", "feedparser", "gdeltdoc"])

    def test_allowlist_rejects_restricted_or_unreviewed_sources(self):
        for source in (
            "nse",
            "bse",
            "jugaad_data",
            "nselib",
            "screener",
            "yfinance",
            "tvdatafeed",
            "upstox",
        ):
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    enforce_source_allowlist([source])

    def test_route_summary_accepts_only_expected_ready_sources(self):
        frame = FakeFrame([
            {"source": "feedparser", "status": "ready"},
            {"source": "gdeltdoc", "status": "ready"},
            {"source": "yfinance", "status": "skip: blocked by policy"},
        ])
        result = route_summary(frame, {"feedparser", "gdeltdoc"})
        self.assertEqual(result["ready_sources"], ["feedparser", "gdeltdoc"])
        self.assertEqual(result["unexpected_ready_sources"], [])

    def test_route_summary_fails_closed_on_unexpected_ready_source(self):
        frame = FakeFrame([
            {"source": "nse", "status": "ready"},
        ])
        with self.assertRaises(ValueError):
            route_summary(frame, {"feedparser", "gdeltdoc"})


if __name__ == "__main__":
    unittest.main()
