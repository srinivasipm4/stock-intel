import sqlite3
import unittest
from datetime import timezone

from research_engine.identifiers import parse_watchlist_code, validate_security_rows
from research_engine.market_data import parse_bhavcopy_csv, parse_bhavcopy_zip, select_security_records, validate_eod_row
from research_engine.ownership import extract_shareholding_xbrl
from research_engine.news import canonicalize_url, normalize_published, group_duplicate_news, classify_exchange_event, parse_rss_atom
from research_engine.scoring import calculate_financial_metrics, score_opportunity, validate_peer_comparability
from research_engine.macro_data import validate_public_data_url, parse_public_csv
from research_engine.storage import connect, insert_article


class SecurityIdentityTests(unittest.TestCase):
    def test_bse_numeric_code(self):
        key = parse_watchlist_code("BOM:505685")
        self.assertEqual((key.exchange, key.segment, key.symbol_or_code), ("BSE", "EQUITY", "505685"))

    def test_explicit_and_verified_sme_codes(self):
        self.assertEqual(parse_watchlist_code("NSE:SME:GGBL").segment, "SME")
        self.assertEqual(parse_watchlist_code("NSE:TAC").segment, "SME")
        self.assertEqual(parse_watchlist_code("NSE:ORIANA").segment, "SME")

    def test_does_not_guess_unknown_exchange_or_bad_bse_code(self):
        with self.assertRaises(ValueError):
            parse_watchlist_code("NSE:SME")
        with self.assertRaises(ValueError):
            parse_watchlist_code("BOM:ABC")
        with self.assertRaises(ValueError):
            parse_watchlist_code("XYZ:ABC")

    def test_watchlist_audit_preserves_invalid_and_duplicate_rows(self):
        result = validate_security_rows([
            {"CODE": "NSE:ABC"}, {"CODE": "NSE:ABC"},
            {"CODE": ""}, {"CODE": "NSE:SME:GGBL"},
        ])
        self.assertEqual(len(result["valid"]), 2)
        self.assertEqual(len(result["duplicates"]), 1)
        self.assertEqual(result["blank_rows"], [4])


class MarketDataTests(unittest.TestCase):
    NSE_CSV = """TradDt,TckrSymb,SctySrs,ISIN,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol
2026-12-24,GGBL,SM,INE0R8C01018,120,140,118,135,12000
2026-12-24,ABC,EQ,INE000A01001,10,12,9,11,5000
"""
    BSE_CSV = """SC_CODE,SC_NAME,DATE1,OPEN,HIGH,LOW,CLOSE,NO_OF_SHRS,ISIN_CODE
505685,TAPARIA TOOLS LTD,24-Dec-2026,15,16,14,15.46,100,INE083C01022
"""

    def test_parse_nse_sme_and_match_symbol_segment(self):
        rows = parse_bhavcopy_csv(self.NSE_CSV, "NSE", "fixture")
        result = select_security_records(rows, parse_watchlist_code("NSE:SME:GGBL"))
        self.assertEqual(len(result["valid"]), 1)
        self.assertEqual(result["valid"][0]["close"], 135.0)
        self.assertEqual(result["valid"][0]["segment"], "SME")

    def test_sme_does_not_match_regular_equity_series(self):
        rows = parse_bhavcopy_csv(self.NSE_CSV, "NSE", "fixture")
        result = select_security_records(rows, parse_watchlist_code("NSE:SME:ABC"))
        self.assertEqual(result["candidate_count"], 0)

    def test_parse_bse_scrip_code_not_company_name(self):
        rows = parse_bhavcopy_csv(self.BSE_CSV, "BSE", "fixture")
        result = select_security_records(rows, parse_watchlist_code("BOM:505685"))
        self.assertEqual(len(result["valid"]), 1)
        self.assertEqual(result["valid"][0]["close"], 15.46)

    def test_quarantines_invalid_ohlc(self):
        row = parse_bhavcopy_csv(
            "TradDt,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n2026-12-24,ABC,EQ,10,8,9,9,100",
            "NSE"
        )[0]
        ok, errors = validate_eod_row(row)
        self.assertFalse(ok)
        self.assertIn("low_exceeds_high", errors)

    def test_parse_zip(self):
        import io, zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("bhav.csv", self.NSE_CSV)
        rows = parse_bhavcopy_zip(buf.getvalue(), "NSE", "zip-fixture")
        self.assertEqual(len(rows), 2)


class OwnershipTests(unittest.TestCase):
    SAMPLE = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance">
<context id="q"><entity><identifier scheme="test">INE12345</identifier></entity><period><instant>2026-09-30</instant></period><scenario><explicitMember dimension="HolderAxis">PromoterAndPromoterGroup</explicitMember></scenario></context>
<unit id="pure"><measure>pure</measure></unit>
<ShareholdingPercentage contextRef="q" unitRef="pure" decimals="2">55.25</ShareholdingPercentage>
</xbrl>"""

    def test_extracts_but_does_not_auto_enable_ownership_scoring(self):
        result = extract_shareholding_xbrl(self.SAMPLE, {"INE12345"})
        self.assertTrue(result["identity_valid"])
        self.assertEqual(result["facts"][0]["shareholder_group_candidate"], "promoter_promoter_group")
        self.assertFalse(result["eligible_for_ownership_scoring"])

    def test_rejects_mismatched_issuer(self):
        result = extract_shareholding_xbrl(self.SAMPLE, {"OTHER"})
        self.assertFalse(result["identity_valid"])


class NewsTests(unittest.TestCase):
    def test_url_canonicalization_removes_tracking(self):
        self.assertEqual(canonicalize_url("https://EXAMPLE.com/a/?utm_source=x&ref=1#top"),
                         "https://example.com/a?ref=1")

    def test_naive_timestamp_is_not_silently_assigned_timezone(self):
        result = normalize_published("2026-12-28 10:00:00")
        self.assertEqual(result["status"], "timezone_unknown")
        self.assertIsNone(result["iso_utc"])

    def test_aware_timestamp_normalizes_to_utc_and_ist(self):
        result = normalize_published("2026-12-28T10:00:00+05:30")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["iso_utc"], "2026-12-28T04:30:00+00:00")
        self.assertEqual(result["ist_date"], "2026-12-28")

    def test_feedparser_handles_namespaced_atom(self):
        xml = b'''<feed xmlns="http://www.w3.org/2005/Atom"><title>Example</title><entry><title>Order win for ABC</title><link href="https://example.com/a" rel="alternate"/><updated>2026-12-28T10:00:00+05:30</updated></entry></feed>'''
        result = parse_rss_atom(xml, "fixture")
        self.assertEqual(len(result["entries"]), 1)
        self.assertEqual(result["entries"][0]["title"], "Order win for ABC")
        self.assertFalse(result["bozo"])

    def test_duplicate_group_requires_same_verified_issuer_and_time(self):
        base = {"published_utc": "2026-12-28T05:00:00+00:00"}
        articles = [
            dict(base, issuer_id="NSE:ABC", title="ABC wins major power supply order"),
            dict(base, issuer_id="NSE:ABC", title="ABC wins major power supply order today"),
            dict(base, issuer_id="NSE:XYZ", title="ABC wins major power supply order"),
            dict(base, title="ABC wins major power supply order"),
        ]
        groups = group_duplicate_news(articles, threshold=0.65)
        self.assertIn([0, 1], groups)
        self.assertIn([2], groups)
        self.assertIn([3], groups)

    def test_risk_event_precedes_positive_candidate(self):
        result = classify_exchange_event(
            "Company receives order amid pledge invocation",
            "Pledge of promoter shares invoked",
            issuer_verified=True, source_type="NSE"
        )
        self.assertEqual(result["event_type"], "promoter_pledge_or_encumbrance")
        self.assertEqual(result["investment_impact"], "not_assessed")

    def test_unverified_or_non_exchange_event_is_quarantined(self):
        result = classify_exchange_event(
            "ABC wins order", "", issuer_verified=False, source_type="Google News"
        )
        self.assertEqual(result["treatment"], "quarantine")


class ScoringTests(unittest.TestCase):
    def test_financial_ratios_and_zero_denominator(self):
        current = {"revenue": 120, "pat": 12, "average_equity": 100,
                   "ebit": 20, "capital_employed": 200,
                   "operating_cash_flow": 9, "total_debt": 20,
                   "total_equity": 100, "pledged_promoter_shares": 5,
                   "promoter_shares": 50}
        prior = {"revenue": 100, "pat": 10}
        values = calculate_financial_metrics(current, prior)
        self.assertAlmostEqual(values["revenue_growth"], 0.2)
        self.assertAlmostEqual(values["pat_growth"], 0.2)
        self.assertAlmostEqual(values["roe"], 0.12)
        self.assertAlmostEqual(values["operating_cash_to_pat"], 0.75)

    def test_opportunity_score_reweights_only_when_coverage_valid(self):
        scores = {"business_quality": 80, "growth_reinvestment": 70,
                  "valuation": 60, "ownership_governance": 90,
                  "industry_opportunity": None, "price_momentum": None}
        result = score_opportunity(scores)
        self.assertEqual(result["status"], "CALCULATED")
        self.assertEqual(result["available_components"], 4)
        self.assertAlmostEqual(result["score"], 74.44, places=2)

    def test_insufficient_data_guardrail(self):
        result = score_opportunity({"business_quality": 80, "growth_reinvestment": 70})
        self.assertEqual(result["status"], "INSUFFICIENT_DATA")
        self.assertIsNone(result["score"])

    def test_rejects_out_of_range_score(self):
        with self.assertRaises(ValueError):
            score_opportunity({"business_quality": 101})

    def test_company_type_metric_sets_are_distinct(self):
        bank = validate_peer_comparability("banks", ["ROA", "NIM"])
        nbfc = validate_peer_comparability("nbfcs", ["ROA", "ROE"])
        self.assertNotEqual(bank["required_metrics"], nbfc["required_metrics"])
        self.assertFalse(bank["comparable"])


class MacroAndStorageTests(unittest.TestCase):
    def test_only_official_https_hosts_allowed(self):
        validate_public_data_url("https://api.data.gov.in/resource/example")
        with self.assertRaises(ValueError):
            validate_public_data_url("http://api.data.gov.in/resource/example")
        with self.assertRaises(ValueError):
            validate_public_data_url("https://example.org/data.csv")

    def test_csv_import_preserves_source_and_columns(self):
        result = parse_public_csv(b"Date,Value\n2026-12-28,6.5\n", "RBI DBIE")
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["source"], "RBI DBIE")

    def test_sqlite_url_deduplication_is_idempotent(self):
        connection = connect(":memory:")
        first = insert_article(connection, canonical_url="https://example.com/a",
                                title="ABC order", published_at_utc=None, source="NSE")
        second = insert_article(connection, canonical_url="https://example.com/a",
                                 title="ABC order updated", published_at_utc=None, source="NSE")
        self.assertTrue(first[1])
        self.assertFalse(second[1])
        self.assertEqual(first[0], second[0])
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM articles").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
