import unittest

from opportunity_radar.stage_a import (
    Listing, merge_listings, parse_bse_scrip_master,
    parse_nse_equity_master, parse_rss,
)


class OpportunityRadarStageATests(unittest.TestCase):
    def test_nse_master_parses_and_preserves_series(self):
        csv_text = "SYMBOL,NAME OF COMPANY,SERIES,ISIN NUMBER\nABC,ABC Limited,EQ,INE000A01000\n"
        rows = parse_nse_equity_master(csv_text)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].symbol, "ABC")
        self.assertEqual(rows[0].series, "EQ")
        self.assertEqual(rows[0].isin, "INE000A01000")

    def test_bse_master_keeps_equity_and_excludes_non_equity(self):
        csv_text = (
            "Scrip Code,Instrument Code,Scrip Name,ISIN CODE,Security Type Flag\n"
            "500001,ABC,ABC Limited,INE000A01000,EQ\n"
            "900001,ABCMF,ABC Mutual Fund,INF000000000,MF\n"
        )
        rows = parse_bse_scrip_master(csv_text)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].exchange_code, "500001")

    def test_cross_listed_company_joins_only_by_isin(self):
        rows = [
            Listing("NSE", "ABC", "ABC Limited", "INE000A01000", "EQ"),
            Listing("BSE", "ABC", "ABC Limited", "INE000A01000", "", "EQ", "500001"),
            Listing("NSE", "ABCD", "ABCD Limited", "INE000B01000", "EQ"),
        ]
        merged = merge_listings(rows)
        self.assertEqual(len(merged), 2)
        abc = next(x for x in merged if x["isin"] == "INE000A01000")
        self.assertEqual(abc["exchanges"], ["BSE", "NSE"])

    def test_missing_isin_does_not_fuzzy_merge(self):
        rows = [
            Listing("NSE", "ABC", "ABC Limited", ""),
            Listing("BSE", "ABC", "ABC Ltd", ""),
        ]
        self.assertEqual(len(merge_listings(rows)), 2)

    def test_rss_parses_and_hashes_headline(self):
        xml = """<rss><channel><item><title>ABC wins order</title>
        <link>https://example.com/a</link><pubDate>Mon, 28 Dec 2026 10:00:00 +0530</pubDate>
        </item></channel></rss>"""
        items = parse_rss(xml, "Example", "https://example.com/feed")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "ABC wins order")
        self.assertTrue(items[0].published_at.endswith("+00:00"))
        self.assertEqual(len(items[0].content_hash), 64)

    def test_invalid_feed_fails_explicitly(self):
        with self.assertRaises(ValueError):
            parse_rss("<broken", "Example", "https://example.com/feed")

    def test_empty_master_fails_closed(self):
        with self.assertRaises(ValueError):
            parse_nse_equity_master("SYMBOL,NAME OF COMPANY,SERIES,ISIN NUMBER\n")


if __name__ == "__main__":
    unittest.main()
