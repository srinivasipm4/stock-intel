import sqlite3
import unittest
from datetime import timezone, date

from research_engine.identifiers import (parse_watchlist_code, validate_security_rows, EffectiveSecurityIdentity, resolve_effective_identity)
from research_engine.market_data import parse_bhavcopy_csv, parse_bhavcopy_zip, select_security_records, validate_eod_row, enrich_with_delivery
from research_engine.ownership import extract_shareholding_xbrl
from research_engine.news import canonicalize_url, normalize_published, group_duplicate_news, classify_exchange_event, parse_rss_atom, AIResearchSummary
from research_engine.scoring import calculate_financial_metrics, score_opportunity, validate_peer_comparability, peer_percentile_score
from research_engine.macro_data import validate_public_data_url, parse_public_csv, parse_amfi_nav_text, fetch_data_gov_in_resource
from research_engine.storage import connect, insert_article
from research_engine.security_master import parse_security_master_csv, reconcile_watchlist_security, audit_watchlist_against_master
from research_engine.source_catalog import discover_nse_report_links, validate_official_download_url


class SecurityIdentityTests(unittest.TestCase):
    def test_bse_numeric_code(self):
        key = parse_watchlist_code("BOM:505685")
        self.assertEqual((key.exchange, key.segment, key.symbol_or_code), ("BSE", "EQUITY", "505685"))

    def test_explicit_and_verified_sme_codes(self):
        self.assertEqual(parse_watchlist_code("NSE:SME:GGBL").segment, "SME")
        self.assertEqual(parse_watchlist_code("NSE:TAC").segment, "SME")
        self.assertEqual(parse_watchlist_code("NSE:ORIANA").segment, "SME")

    def test_effective_dated_isin_resolution_handles_corporate_actions(self):
        records = [
            EffectiveSecurityIdentity("NSE", "SME", "ORIANA", "OLDISIN", date(2024, 1, 1), date(2026, 11, 5)),
            EffectiveSecurityIdentity("NSE", "SME", "ORIANA", "NEWISIN", date(2026, 11, 6), None),
        ]
        old = resolve_effective_identity(records, "NSE", "ORIANA", date(2026, 11, 5))
        new = resolve_effective_identity(records, "NSE", "ORIANA", date(2026, 11, 6))
        self.assertEqual(old.isin, "OLDISIN")
        self.assertEqual(new.isin, "NEWISIN")

    def test_effective_dated_identity_rejects_missing_record(self):
        with self.assertRaises(ValueError):
            resolve_effective_identity([], "NSE", "ABC", date(2026, 1, 1))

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

    def test_empty_and_punctuation_only_titles_do_not_crash_similarity(self):
        self.assertEqual(group_duplicate_news([{"title": ""}, {"title": "!!!"}]), [[0], [1]])

    def test_ai_summary_schema_rejects_invalid_sentiment_or_missing_source(self):
        good = AIResearchSummary(
            issuer_id="NSE:ABC", sentiment="Positive", sentiment_score=40,
            materiality="Medium", evidence_urls=["https://nseindia.com/filing.pdf"]
        )
        self.assertEqual(good.sentiment, "Positive")
        with self.assertRaises(Exception):
            AIResearchSummary(
                issuer_id="NSE:ABC", sentiment="Bullish", sentiment_score=40,
                materiality="Medium", evidence_urls=[]
            )

    def test_promoter_pledge_and_order_cancellation_are_risk_events(self):
        pledge = classify_exchange_event("Promoter pledge invoked", "",
                                         issuer_verified=True, source_type="BSE")
        cancelled = classify_exchange_event("Major order cancelled", "",
                                             issuer_verified=True, source_type="NSE")
        self.assertEqual(pledge["treatment"], "risk")
        self.assertEqual(cancelled["treatment"], "risk")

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
        self.assertAlmostEqual(result["score"], 74.12, places=2)

    def test_peer_percentile_uses_supplied_peer_set_not_fixed_thresholds(self):
        self.assertEqual(peer_percentile_score(8, [2, 4, 6, 8, 10]), 70.0)
        self.assertEqual(peer_percentile_score(8, [2, 4, 6, 8, 10], higher_is_better=False), 30.0)
        self.assertIsNone(peer_percentile_score(8, []))

    def test_missing_comparison_period_returns_missing_growth_not_zero(self):
        result = calculate_financial_metrics({"revenue": 10, "pat": 2}, {"revenue": 0, "pat": None})
        self.assertIsNone(result["revenue_growth"])
        self.assertIsNone(result["pat_growth"])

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

    def test_amfi_nav_parser_does_not_label_nav_as_ownership_or_flows(self):
        result = parse_amfi_nav_text(
            b"12345;INF000000001;INF000000002;INF000000003;Example Equity Fund;123.456;28-Dec-2026\\n"
        )
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["data_type"], "scheme_nav_not_fii_dii_or_stock_ownership")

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



class SecurityMasterAndSourceCatalogueTests(unittest.TestCase):
    def test_security_master_csv_gzip_and_effective_date_parsing(self):
        import gzip
        csv_payload = b"TradgStartDt,TckrSymb,SctySrs,ISIN,FinInstrmId\\n2026-01-01,GGBL,SM,INE0R8C01018,\\n"
        parsed = parse_security_master_csv(gzip.compress(csv_payload), "NSE")
        self.assertEqual(parsed[0]["symbol"], "GGBL")
        self.assertEqual(parsed[0]["segment"], "SME")
        self.assertEqual(parsed[0]["isin"], "INE0R8C01018")

    def test_watchlist_security_master_match_is_exact(self):
        master = [
            {"exchange": "NSE", "symbol": "GGBL", "segment": "SME", "scrip_code": "", "isin": "INE0R8C01018"}
        ]
        result = reconcile_watchlist_security({"CODE": "NSE:SME:GGBL"}, master)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["security"]["isin"], "INE0R8C01018")
        wrong = reconcile_watchlist_security({"CODE": "NSE:SME:AGI"}, master)
        self.assertEqual(wrong["status"], "not_found")

    def test_master_audit_reports_coverage_and_ambiguity(self):
        rows = [{"CODE": "NSE:SME:GGBL"}, {"CODE": "NSE:TAC"}]
        master = [
            {"exchange": "NSE", "symbol": "GGBL", "segment": "SME", "scrip_code": ""},
            {"exchange": "NSE", "symbol": "TAC", "segment": "SME", "scrip_code": ""},
            {"exchange": "NSE", "symbol": "TAC", "segment": "SME", "scrip_code": ""},
        ]
        audit = audit_watchlist_against_master(rows, master)
        self.assertEqual(audit["counts"]["matched"], 1)
        self.assertEqual(audit["counts"]["ambiguous"], 1)

    def test_nse_catalogue_discovery_uses_explicit_links_only(self):
        html = b"""<html><body>
        <a href="https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM.zip">CM-UDiFF Common Bhavcopy Final (zip)</a>
        <a href="https://nsearchives.nseindia.com/content/sme/sme28122026.csv">SME - Bhavcopy file (csv)</a>
        <a href="https://www.bseindia.com/download/file.zip">BSE Equity Bhavcopy</a>
        <a href="https://nsearchives.nseindia.com/security.csv.gz">CM - MII - Security File (.gz)</a>
        </body></html>"""
        links = discover_nse_report_links(html)
        datasets = {item["dataset"] for item in links}
        self.assertEqual(datasets, {"regular_eod", "sme_eod", "security_master"})

    def test_bse_automation_is_disabled_pending_terms_or_licence(self):
        with self.assertRaises(ValueError):
            validate_official_download_url("https://www.bseindia.com/download/BhavCopy/file.zip")
        validate_official_download_url("https://nsearchives.nseindia.com/content/cm/file.zip")


class DeliveryDataTests(unittest.TestCase):
    def test_delivery_file_join_uses_security_and_date(self):
        bhav = parse_bhavcopy_csv(
            "TradDt,TckrSymb,SctySrs,ISIN,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\\n2026-12-24,GGBL,SM,INE0R8C01018,120,140,118,135,1000",
            "NSE"
        )
        delivery = parse_bhavcopy_csv(
            "TradDt,TckrSymb,SctySrs,ISIN,DlvryQty\\n2026-12-24,GGBL,SM,INE0R8C01018,400",
            "NSE"
        )
        result = enrich_with_delivery(bhav, delivery)
        self.assertEqual(result["rows"][0]["delivery_status"], "matched")
        self.assertEqual(result["rows"][0]["delivery_pct"], 40.0)
        self.assertEqual(result["missing"], [])


class MacroApiTests(unittest.TestCase):
    def test_data_gov_in_resource_uses_operator_supplied_key_and_validates_schema(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"total": 1, "count": 1, "records": [{"Date": "2026-12-28"}]}
        )
        with patch("research_engine.macro_data.requests.get", return_value=response) as get:
            result = fetch_data_gov_in_resource(
                "https://api.data.gov.in/resource/test-resource", "test-api-key-1234"
            )
        self.assertEqual(result["count"], 1)
        self.assertEqual(get.call_args.kwargs["params"]["api-key"], "test-api-key-1234")


if __name__ == "__main__":
    unittest.main()
