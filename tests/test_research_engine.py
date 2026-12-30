import sqlite3
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
from datetime import timezone, date

from research_engine.identifiers import (parse_watchlist_code, validate_security_rows, EffectiveSecurityIdentity, resolve_effective_identity, build_effective_security_history)
from research_engine.market_data import parse_bhavcopy_csv, parse_bhavcopy_zip, select_security_records, validate_eod_row, enrich_with_delivery
from research_engine.ownership import (
    extract_shareholding_xbrl, shareholder_group, reconcile_shareholding_summary,
)
from research_engine.institutional_data import parse_fii_dii_activity, fetch_fii_dii_activity
from research_engine.ownership_sources import fetch_shareholding_filing_index, download_shareholding_xbrl
from research_engine.workbook_audit import load_watchlist_xlsx, audit_watchlist_eod, audit_watchlist_metadata, audit_workbook_metadata_file
from research_engine.bse_security_master import parse_bse_security_master_csv, build_exchange_identifier_crosswalk
from research_engine.news import canonicalize_url, normalize_published, group_duplicate_news, classify_exchange_event, parse_rss_atom, AIResearchSummary, build_google_news_rss_url, fetch_rss_feed
from research_engine.scoring import calculate_financial_metrics, calculate_financial_metrics_from_facts, validate_balance_sheet_equation, score_opportunity, validate_peer_comparability, peer_percentile_score
from research_engine.macro_data import validate_public_data_url, parse_public_csv, parse_amfi_nav_text, parse_public_excel, fetch_data_gov_in_resource, fetch_public_csv
from research_engine.storage import (connect, insert_article, insert_security_master_snapshots, load_security_master_snapshots, insert_institutional_flow_snapshots, load_institutional_flow_snapshots, load_security_master_universe)
from research_engine.security_master import parse_security_master_csv, reconcile_watchlist_security, audit_watchlist_against_master, is_valid_isin
from research_engine.source_catalog import (discover_nse_report_links, validate_official_download_url, build_nse_report_url, validate_nse_report_payload, download_latest_nse_catalogue_report, download_nse_daily_report, download_official_file)
from research_engine.issuer_matching import match_article_to_issuer
from research_engine.article_extract import extract_article_html, validate_public_article_url
from research_engine.pdf_extract import locate_statement_pages, extract_selected_pages, download_public_pdf, score_statement_page_text, extract_statement_line_items
from research_engine.price_metrics import calculate_price_metrics
from research_engine.backtest import evaluate_point_in_time_signals
from research_engine.pdf_extract import locate_statement_pages, extract_selected_pages
from research_engine.corporate_actions import adjust_price_history_for_corporate_actions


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


    def test_daily_snapshots_build_inferred_effective_isin_history(self):
        snapshots = [
            {"exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
             "series": "SM", "isin": "INEOLD000001", "observed_on": date(2026, 11, 4)},
            {"exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
             "series": "SM", "isin": "INEOLD000001", "observed_on": date(2026, 11, 5)},
            {"exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
             "series": "SM", "isin": "INENEW000001", "observed_on": date(2026, 11, 7)},
        ]
        history = build_effective_security_history(snapshots)
        records = history["records"]
        self.assertEqual(history["date_basis"], "observed_daily_snapshot_inference")
        self.assertEqual(len(records), 2)
        old = resolve_effective_identity(records, "NSE", "ORIANA", date(2026, 11, 5))
        new = resolve_effective_identity(records, "NSE", "ORIANA", date(2026, 11, 7))
        self.assertEqual(old.isin, "INEOLD000001")
        self.assertEqual(old.effective_to, date(2026, 11, 6))
        self.assertEqual(new.isin, "INENEW000001")
        self.assertEqual(new.effective_from, date(2026, 11, 7))
        self.assertEqual(new.date_basis, "observed_daily_snapshot_inference")

    def test_same_isin_with_multiple_series_and_instrument_ids_is_one_identity(self):
        snapshots = [
            {"exchange": "NSE", "segment": "SME", "symbol": "GGBL",
             "series": "SM", "scrip_code": "24439", "isin": "INE0R8C01018",
             "observed_on": date(2026, 12, 28)},
            {"exchange": "NSE", "segment": "SME", "symbol": "GGBL",
             "series": "ST", "scrip_code": "24442", "isin": "INE0R8C01018",
             "observed_on": date(2026, 12, 28)},
        ]
        history = build_effective_security_history(snapshots)
        self.assertEqual(len(history["records"]), 1)
        identity = resolve_effective_identity(history["records"], "NSE", "GGBL", date(2026, 12, 28))
        self.assertEqual(identity.isin, "INE0R8C01018")
        self.assertEqual(history["ambiguous_observations"], [])

    def test_official_same_isin_series_variants_merge_into_one_effective_interval(self):
        snapshots = [
            {"exchange": "NSE", "segment": "SME", "symbol": "GGBL",
             "series": "SM", "scrip_code": "24439", "isin": "INE0R8C01018",
             "observed_on": date(2026, 12, 28),
             "effective_from": date(2014, 7, 13), "effective_to": None},
            {"exchange": "NSE", "segment": "SME", "symbol": "GGBL",
             "series": "ST", "scrip_code": "24442", "isin": "INE0R8C01018",
             "observed_on": date(2026, 12, 28),
             "effective_from": date(2014, 7, 13), "effective_to": None},
        ]
        history = build_effective_security_history(snapshots)
        self.assertEqual(len(history["records"]), 1)
        identity = resolve_effective_identity(history["records"], "NSE", "GGBL", date(2026, 12, 28))
        self.assertEqual(identity.isin, "INE0R8C01018")

    def test_official_exchange_effective_dates_override_snapshot_inference(self):
        snapshots = [
            {"exchange": "NSE", "segment": "EQUITY", "symbol": "RELIANCE",
             "series": "EQ", "scrip_code": "12345", "isin": "INE002A01018",
             "observed_on": date(2026, 12, 28),
             "effective_from": date(2000, 1, 1), "effective_to": None},
        ]
        history = build_effective_security_history(snapshots)
        self.assertEqual(history["date_basis"], "official_exchange_effective_dates")
        identity = resolve_effective_identity(history["records"], "NSE", "RELIANCE", date(2020, 1, 1))
        self.assertEqual(identity.isin, "INE002A01018")
        self.assertEqual(identity.effective_from, date(2000, 1, 1))
        self.assertEqual(identity.date_basis, "official_exchange_effective_dates")

    def test_official_effective_date_transition_resolves_old_and_new_isin(self):
        snapshots = [
            {"exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
             "series": "SM", "isin": "INEOLD000001", "observed_on": date(2026, 12, 28),
             "effective_from": date(2024, 1, 1), "effective_to": date(2026, 11, 5)},
            {"exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
             "series": "SM", "isin": "INENEW000001", "observed_on": date(2026, 12, 28),
             "effective_from": date(2026, 11, 6), "effective_to": None},
        ]
        history = build_effective_security_history(snapshots)
        old = resolve_effective_identity(history["records"], "NSE", "ORIANA", date(2026, 11, 5))
        new = resolve_effective_identity(history["records"], "NSE", "ORIANA", date(2026, 11, 6))
        self.assertEqual(old.isin, "INEOLD000001")
        self.assertEqual(new.isin, "INENEW000001")
        self.assertEqual(history["date_basis"], "official_exchange_effective_dates")

    def test_conflicting_daily_snapshot_identities_are_quarantined(self):
        snapshots = [
            {"exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
             "isin": "INEOLD000001", "observed_on": date(2026, 11, 4)},
            {"exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
             "isin": "INENEW000001", "observed_on": date(2026, 11, 5)},
            {"exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
             "isin": "INEOTHER0001", "observed_on": date(2026, 11, 5)},
        ]
        history = build_effective_security_history(snapshots)
        self.assertEqual(history["records"], [])
        self.assertEqual(len(history["ambiguous_observations"]), 1)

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

    def test_sme_st_series_is_normalized_and_matched(self):
        csv_payload = (
            "TradDt,TckrSymb,SctySrs,ISIN,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n"
            "2026-12-24,STOCKX,ST,INE000A01001,10,12,9,11,5000"
        )
        rows = parse_bhavcopy_csv(csv_payload, "NSE", "fixture")
        self.assertEqual(rows[0]["segment"], "SME")
        result = select_security_records(rows, parse_watchlist_code("NSE:SME:STOCKX"))
        self.assertEqual(len(result["valid"]), 1)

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


class PDFExtractionTests(unittest.TestCase):
    def test_statement_page_evidence_rejects_contents_only_heading(self):
        contents = "Contents: Consolidated Statement of Profit and Loss 145"
        statement = "Consolidated Statement of Profit and Loss Revenue from operations 1000 Profit before tax 100"
        self.assertEqual(score_statement_page_text("consolidated_profit_and_loss", contents), 0)
        self.assertEqual(score_statement_page_text("consolidated_profit_and_loss", statement), 2)
        cash_flow_contents = "Contents: Consolidated Cash Flow Statement 147"
        cash_flow_single_line = (
            "Consolidated Cash Flow Statement "
            "Net Cash Flow from Operating Activities 192113"
        )
        cash_flow_full = (
            "Consolidated Cash Flow Statement "
            "Net Cash Flow from Operating Activities 192113 "
            "Net Cash Used in Investing Activities (12000) "
            "Net Cash from Financing Activities 5000 "
            "Cash and Cash Equivalents at the End of the Year 45000"
        )
        self.assertEqual(score_statement_page_text("consolidated_cash_flow", cash_flow_contents), 0)
        self.assertEqual(score_statement_page_text("consolidated_cash_flow", cash_flow_single_line), 1)
        self.assertGreaterEqual(score_statement_page_text("consolidated_cash_flow", cash_flow_full), 2)

    def test_locates_and_extracts_only_requested_statement_pages(self):
        import tempfile
        from pathlib import Path
        from reportlab.pdfgen import canvas
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "annual_report.pdf"
            pdf = canvas.Canvas(str(path))
            pdf.drawString(72, 750, "Annual Report 2026")
            pdf.showPage()
            pdf.drawString(72, 750, "Consolidated Statement of Profit and Loss")
            pdf.drawString(72, 720, "Revenue from operations 1000")
            pdf.drawString(72, 700, "Profit before tax 100")
            pdf.showPage()
            pdf.drawString(72, 750, "Consolidated Balance Sheet")
            pdf.save()
            located = locate_statement_pages(str(path), pages_to_scan=10)
            extracted = extract_selected_pages(str(path), located["matches"]["consolidated_profit_and_loss"])
            self.assertIn(2, located["matches"]["consolidated_profit_and_loss"])
            self.assertEqual(extracted["count"], 1)
            self.assertIn("Revenue from operations 1000", extracted["pages"][0]["text"])

    def test_cash_flow_locator_rejects_heading_and_single_line_but_accepts_statement_page(self):
        import tempfile
        from pathlib import Path
        from reportlab.pdfgen import canvas
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cash_flow_report.pdf"
            pdf = canvas.Canvas(str(path))
            pdf.drawString(72, 750, "Contents: Consolidated Cash Flow Statement 147")
            pdf.showPage()
            pdf.drawString(72, 750, "Consolidated Cash Flow Statement")
            pdf.drawString(72, 720, "Net Cash from Operating Activities 192113")
            pdf.showPage()
            pdf.drawString(72, 750, "Consolidated Cash Flow Statement")
            pdf.drawString(72, 720, "Net Cash from Operating Activities 192113")
            pdf.drawString(72, 700, "Net Cash Used in Investing Activities (12000)")
            pdf.drawString(72, 680, "Net Cash from Financing Activities 5000")
            pdf.save()
            located = locate_statement_pages(str(path), pages_to_scan=10)
            self.assertEqual(located["heading_matches"]["consolidated_cash_flow"], [1, 2, 3])
            self.assertEqual(located["matches"]["consolidated_cash_flow"], [3])
            self.assertEqual(
                [candidate["page"] for candidate in located["evidence_candidates"]["consolidated_cash_flow"]],
                [2],
            )

    def test_extracts_indian_cash_flow_values_and_parenthesized_negatives(self):
        text = """
        Net Cash Flow from Operating Activities * 1,92,113 1,78,703
        Net Cash Used in Investing Activities (1,01,089) (1,37,535)
        Net Cash Flow from / (used in) Financing Activities (51,549) (31,891)
        Net Increase in Cash and Cash Equivalents 39,475 9,277
        """
        result = extract_statement_line_items(text, {
            "operating": r"net cash flow from operating activities",
            "investing": r"net cash used in investing activities",
            "financing": r"net cash flow from.*financing activities",
            "net_increase": r"net increase in cash and cash equivalents",
        })
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["items"]["operating"]["current_value"], 192113)
        self.assertEqual(result["items"]["operating"]["comparative_value"], 178703)
        self.assertEqual(result["items"]["investing"]["current_value"], -101089)
        self.assertEqual(result["items"]["investing"]["comparative_value"], -137535)
        self.assertEqual(result["items"]["financing"]["current_value"], -51549)
        self.assertEqual(result["items"]["financing"]["comparative_value"], -31891)
        self.assertEqual(result["items"]["net_increase"]["current_value"], 39475)
        self.assertEqual(result["items"]["net_increase"]["comparative_value"], 9277)

    def test_extract_statement_line_items_fails_closed_on_ambiguous_rows(self):
        result = extract_statement_line_items(
            "Net Cash Used in Investing Activities (100)\nNet Cash Used in Investing Activities (200)",
            {"investing": r"net cash used in investing activities"},
        )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["items"]["investing"]["status"], "ambiguous")

    def test_selected_pdf_pages_reject_out_of_bounds(self):
        import tempfile
        from pathlib import Path
        from reportlab.pdfgen import canvas
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "one_page.pdf"
            pdf = canvas.Canvas(str(path))
            pdf.drawString(72, 750, "One page")
            pdf.save()
            with self.assertRaises(ValueError):
                extract_selected_pages(str(path), [2])


class BSESecurityMasterTests(unittest.TestCase):
    def test_parses_documented_bse_master_and_filters_non_equity(self):
        payload = (
            "Scrip Code,Instrument Code,Group Name,Scrip Name,ISIN CODE,Market Lot,Face Value,Security Type Flag\n"
            "500325,RELIANCE,A,Reliance Industries Limited,INE002A01018,1,1000,EQ\n"
            "100001,MFSCHEME,MF,Mutual Fund Scheme,INF000000001,1,100,MF\n"
        )
        result = parse_bse_security_master_csv(payload, date(2026, 12, 28), "BSE_EQ_SCRIP_28122026.csv")
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["records"][0]["scrip_code"], "500325")
        self.assertEqual(result["records"][0]["isin"], "INE002A01018")
        self.assertEqual(result["non_equity_rows_skipped"], 1)
        connection = connect(":memory:")
        stored = insert_security_master_snapshots(connection, result["records"])
        self.assertEqual(stored["inserted"], 1)
        loaded = load_security_master_snapshots(connection, "BSE", "RELIANCE")
        self.assertEqual(loaded[0]["scrip_code"], "500325")
        self.assertEqual(loaded[0]["isin"], "INE002A01018")

    def test_parses_bse_positional_file_and_flags_invalid_isin(self):
        payload = (
            "500325,RELIANCE,A,Reliance Industries Limited,INE002A01018,1,1000,EQ\n"
            "500326,BAD,A,Bad ISIN,NOTANISIN,1,1000,EQ\n"
        )
        result = parse_bse_security_master_csv(payload, date(2026, 12, 28))
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(len(result["invalid_rows"]), 1)

    def test_builds_exact_isin_crosswalk_for_xbrl_entity_identifier(self):
        nse = [{
            "exchange": "NSE", "symbol": "RELIANCE", "isin": "INE002A01018",
            "observed_on": "2026-12-28", "company_name": "Reliance Industries Limited",
        }]
        bse = [{
            "exchange": "BSE", "scrip_code": "500325", "symbol": "RELIANCE",
            "isin": "INE002A01018", "observed_on": "2026-12-28",
        }]
        result = build_exchange_identifier_crosswalk(nse, bse)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["matches"][0]["bse_entity_id_for_xbrl"], "500325")
        self.assertEqual(result["matches"][0]["identity_basis"], "exact_isin_cross_exchange")

    def test_crosswalk_can_be_built_from_stored_dated_security_masters(self):
        connection = connect(":memory:")
        nse_rows = [{
            "exchange": "NSE", "segment": "EQUITY", "symbol": "RELIANCE",
            "series": "EQ", "scrip_code": "12345", "isin": "INE002A01018",
            "observed_on": "2026-12-28", "raw_fields": {"FinInstrmNm": "Reliance Industries Limited"},
        }]
        bse_result = parse_bse_security_master_csv(
            "Scrip Code,Instrument Code,Group Name,Scrip Name,ISIN CODE,Market Lot,Face Value,Security Type Flag\n"
            "500325,RELIANCE,A,Reliance Industries Limited,INE002A01018,1,1000,EQ\n",
            date(2026, 12, 28),
        )
        insert_security_master_snapshots(connection, nse_rows)
        insert_security_master_snapshots(connection, bse_result["records"])
        nse_snapshot = load_security_master_universe(connection, "NSE", "2026-12-28")
        bse_snapshot = load_security_master_universe(connection, "BSE", "2026-12-28")
        crosswalk = build_exchange_identifier_crosswalk(nse_snapshot, bse_snapshot)
        self.assertEqual(crosswalk["status"], "COMPLETE")
        self.assertEqual(crosswalk["matches"][0]["bse_scrip_code"], "500325")

    def test_crosswalk_rejects_mixed_observation_dates_within_one_master(self):
        result = build_exchange_identifier_crosswalk(
            [{"symbol": "RELIANCE", "isin": "INE002A01018", "observed_on": "2026-12-28"}],
            [
                {"scrip_code": "500325", "isin": "INE002A01018", "observed_on": "2026-12-28"},
                {"scrip_code": "500325", "isin": "INE002A01018", "observed_on": "2026-12-27"},
            ],
        )
        self.assertEqual(result["match_count"], 1)
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertFalse(result["matches"][0]["observation_dates_aligned"])

    def test_crosswalk_marks_misaligned_snapshot_dates_incomplete(self):
        result = build_exchange_identifier_crosswalk(
            [{"symbol": "RELIANCE", "isin": "INE002A01018", "observed_on": "2026-12-28"}],
            [{"scrip_code": "500325", "isin": "INE002A01018", "observed_on": "2026-09-30"}],
        )
        self.assertEqual(result["match_count"], 1)
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(len(result["date_mismatches"]), 1)

    def test_crosswalk_rejects_mixed_nse_observation_dates_for_one_isin(self):
        result = build_exchange_identifier_crosswalk(
            [
                {"symbol": "RELIANCE", "isin": "INE002A01018", "observed_on": "2026-12-28"},
                {"symbol": "RELIANCE", "isin": "INE002A01018", "observed_on": "2026-12-27"},
            ],
            [{"scrip_code": "500325", "isin": "INE002A01018", "observed_on": "2026-12-28"}],
        )
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(result["match_count"], 1)
        self.assertEqual(
            result["matches"][0]["nse_observed_dates"],
            ["2026-12-27", "2026-12-28"],
        )
        self.assertEqual(len(result["date_mismatches"]), 1)

    def test_crosswalk_quarantines_duplicate_bse_codes_for_same_isin(self):
        nse = [{"symbol": "RELIANCE", "isin": "INE002A01018"}]
        bse = [
            {"scrip_code": "500325", "isin": "INE002A01018"},
            {"scrip_code": "500326", "isin": "INE002A01018"},
        ]
        result = build_exchange_identifier_crosswalk(nse, bse)
        self.assertEqual(result["matches"], [])
        self.assertEqual(len(result["ambiguous"]), 1)
        self.assertEqual(result["status"], "INCOMPLETE")


class InstitutionalFlowTests(unittest.TestCase):
    def test_shareholding_summary_reconciles_pure_fraction_xbrl_for_one_filing(self):
        facts = [
            {"concept": "shareholdingasapercentageoftotalnumberofshares",
             "period": {"instant": "2026-09-30"}, "raw_value": "0.5044",
             "unit_ref": "pure", "dimensions": [{"member": "in-bse-shp:ShareholdingOfPromoterAndPromoterGroupMember"}]},
            {"concept": "shareholdingasapercentageoftotalnumberofshares",
             "period": {"instant": "2026-09-30"}, "raw_value": "0.4956",
             "unit_ref": "pure", "dimensions": [{"member": "in-bse-shp:PublicShareholdingMember"}]},
            {"concept": "shareholdingasapercentageoftotalnumberofshares",
             "period": {"instant": "2026-09-30"}, "raw_value": "1",
             "unit_ref": "pure", "dimensions": [{"member": "in-bse-shp:ShareholdingPatternMember"}]},
        ]
        result = reconcile_shareholding_summary(
            facts, {"pr_and_prgrp": "50.44", "public_val": "49.56"}, "2026-09-30"
        )
        self.assertEqual(result["status"], "RECONCILED")
        self.assertEqual(result["scale_factor"], "100")
        self.assertTrue(result["promoter_matches"])
        self.assertTrue(result["public_matches"])
        self.assertTrue(result["total_matches_100"])

    def test_shareholding_summary_does_not_accept_mismatched_reported_total(self):
        facts = [
            {"concept": "shareholdingasapercentageoftotalnumberofshares",
             "period": {"instant": "2026-09-30"}, "raw_value": "0.5044",
             "unit_ref": "pure", "dimensions": [{"member": "in-bse-shp:ShareholdingOfPromoterAndPromoterGroupMember"}]},
            {"concept": "shareholdingasapercentageoftotalnumberofshares",
             "period": {"instant": "2026-09-30"}, "raw_value": "0.4956",
             "unit_ref": "pure", "dimensions": [{"member": "in-bse-shp:PublicShareholdingMember"}]},
            {"concept": "shareholdingasapercentageoftotalnumberofshares",
             "period": {"instant": "2026-09-30"}, "raw_value": "1",
             "unit_ref": "pure", "dimensions": [{"member": "in-bse-shp:ShareholdingPatternMember"}]},
        ]
        result = reconcile_shareholding_summary(
            facts, {"pr_and_prgrp": "50.44", "public_val": "49.00"}, "2026-09-30"
        )
        self.assertEqual(result["status"], "MISMATCH")
        self.assertFalse(result["public_matches"])

    SAMPLE = [
        {"category": "FII/FPI *", "date": "28-Dec-2026",
         "buyValue": "1000.00", "sellValue": "1200.00", "netValue": "-200.00"},
        {"category": "DII **", "date": "28-Dec-2026",
         "buyValue": "1500.00", "sellValue": "1300.00", "netValue": "200.00"},
    ]

    def test_fii_dii_parser_marks_data_provisional_and_market_level(self):
        result = parse_fii_dii_activity(self.SAMPLE)
        self.assertTrue(result["complete_categories"])
        self.assertTrue(result["all_net_values_reconcile"])
        self.assertEqual(result["finality"], "PROVISIONAL")
        self.assertTrue(result["market_level_only"])
        self.assertFalse(result["stock_specific"])
        self.assertEqual(result["rows"][0]["net_value_inr_crore"], -200.0)
        self.assertFalse(result["rows"][0]["scope_verified"])

    def test_fii_dii_parser_rejects_duplicate_categories_and_mixed_dates(self):
        with self.assertRaises(ValueError):
            parse_fii_dii_activity([self.SAMPLE[0], self.SAMPLE[0]])
        with self.assertRaises(ValueError):
            parse_fii_dii_activity([
                self.SAMPLE[0],
                {**self.SAMPLE[1], "date": "29-Dec-2026"},
            ])

    def test_fii_dii_parser_flags_net_value_mismatch(self):
        rows = [dict(self.SAMPLE[0], netValue="-190.00"), self.SAMPLE[1]]
        result = parse_fii_dii_activity(rows)
        self.assertFalse(result["all_net_values_reconcile"])
        self.assertFalse(result["rows"][0]["net_reconciles"])

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_fii_dii_fetch_is_blocked_without_permission_reference(self):
        from unittest.mock import Mock
        session = Mock()
        with patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": ""}):
            with self.assertRaises(PermissionError):
                fetch_fii_dii_activity(session=session)
        session.get.assert_not_called()

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_fii_dii_fetch_uses_official_api_without_redirect_following(self):
        from unittest.mock import Mock
        response = Mock()
        response.status_code = 200
        response.url = "https://www.nseindia.com/api/fiidiiTradeReact"
        response.json.return_value = self.SAMPLE
        session = Mock()
        session.get.return_value = response
        result = fetch_fii_dii_activity(session=session)
        self.assertEqual(result["date"], "2026-12-28")
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
        response.close.assert_called_once()

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_fii_dii_fetch_rejects_untrusted_redirect(self):
        from unittest.mock import Mock
        response = Mock()
        response.status_code = 302
        response.headers = {"Location": "https://evil.example/data"}
        session = Mock()
        session.get.return_value = response
        with self.assertRaises(ValueError):
            fetch_fii_dii_activity(session=session)
        self.assertEqual(session.get.call_count, 1)

    def test_fii_dii_storage_retains_revisions_and_is_idempotent(self):
        connection = connect(":memory:")
        rows = parse_fii_dii_activity(self.SAMPLE)["rows"]
        self.assertEqual(insert_institutional_flow_snapshots(connection, rows),
                         {"inserted": 2, "skipped": 0})
        self.assertEqual(insert_institutional_flow_snapshots(connection, rows),
                         {"inserted": 0, "skipped": 2})
        revised = dict(rows[0], net_value_inr_crore=-199.5, net_reconciles=False)
        self.assertEqual(insert_institutional_flow_snapshots(connection, [revised]),
                         {"inserted": 1, "skipped": 0})
        stored = load_institutional_flow_snapshots(connection, start_date="2026-12-28")
        self.assertEqual(len(stored), 3)
        self.assertEqual({row["finality"] for row in stored}, {"PROVISIONAL"})


class WorkbookAuditTests(unittest.TestCase):
    def test_loads_mainwatchlist_codes_from_xlsx(self):
        import tempfile
        from pathlib import Path
        from openpyxl import Workbook
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "watchlist.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "MainWatchlist"
            sheet.append(["CODE", "Company"])
            sheet.append(["NSE:ABC", "ABC Limited"])
            sheet.append(["BOM:500001", "BSE Limited"])
            sheet.append(["", "Populated row with missing code"])
            sheet.append([None, None])
            workbook.save(path)
            rows = load_watchlist_xlsx(path)
            metadata = audit_workbook_metadata_file(path)
        self.assertEqual([row["CODE"] for row in rows], ["NSE:ABC", "BOM:500001", ""])
        self.assertEqual(metadata["watchlist_metadata"]["counts"]["company_rows"], 2)
        self.assertEqual(metadata["watchlist_metadata"]["counts"]["blank_code"], 1)
        self.assertEqual(metadata["watchlist_metadata"]["counts"]["missing_sector"], 2)
        self.assertEqual(metadata["watchlist_metadata"]["counts"]["missing_industry"], 2)

    def test_watchlist_metadata_audit_flags_missing_identity_and_unclassified_industry(self):
        rows = [
            {"_row_number": 2, "CODE": "INDEXNSE:NIFTY_50", "Sector": "Market Index"},
            {"_row_number": 3, "CODE": "NSE:ETF", "STOCK": "Example ETF",
             "Sector": "ETF - Equity", "Industry": "Equity ETF"},
            {"_row_number": 4, "CODE": "NSE:SME:GGBL", "STOCK": "GGBL",
             "COMPANY": "GGBL", "ALIASES": ["GGBL"],
             "Sector": "Unclassified - SME; verify issuer",
             "Industry": "Unclassified - SME; verify issuer"},
            {"_row_number": 5, "CODE": "NSE:WAAREEENER", "STOCK": "Waaree Energies Ltd",
             "COMPANY": "", "ALIASES": [], "Sector": "Industrials",
             "Industry": "Solar Equipment"},
            {"_row_number": 6, "CODE": "", "STOCK": ""},
        ]
        result = audit_watchlist_metadata(rows)
        self.assertEqual(result["counts"]["index_rows"], 1)
        self.assertEqual(result["counts"]["etf_rows"], 1)
        self.assertEqual(result["counts"]["company_rows"], 2)
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(result["counts"]["blank_code"], 1)
        self.assertEqual(result["counts"]["unclassified_sector_or_industry"], 1)
        self.assertEqual(result["counts"]["missing_company"], 1)
        self.assertEqual(result["counts"]["missing_aliases"], 1)
        self.assertEqual(result["issues"][0]["code"], "NSE:SME:GGBL")
        self.assertEqual(result["issues"][1]["code"], "NSE:WAAREEENER")

    def test_eod_audit_matches_nse_sme_and_bse_and_flags_duplicates(self):
        rows = [
            {"_row_number": 2, "CODE": "NSE:ABC"},
            {"_row_number": 3, "CODE": "BOM:500001"},
            {"_row_number": 4, "CODE": "NSE:SME:GGBL"},
            {"_row_number": 5, "CODE": "NSE:ABC"},
        ]
        trade_day = date(2026, 12, 28)
        records = [
            {"exchange": "NSE", "symbol": "ABC", "series": "EQ", "trade_date": trade_day, "close": 10},
            {"exchange": "BSE", "scrip_code": "500001", "trade_date": trade_day, "close": 20},
            {"exchange": "NSE", "symbol": "GGBL", "series": "SM", "trade_date": trade_day, "close": 30},
        ]
        result = audit_watchlist_eod(rows, records)
        self.assertEqual(result["counts"]["matched"], 3)
        self.assertEqual(result["counts"]["duplicate"], 1)
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(result["trade_dates"], ["2026-12-28"])

    def test_eod_audit_rejects_mixed_trade_dates_and_ambiguous_matches(self):
        rows = [
            {"_row_number": 2, "CODE": "NSE:ABC"},
            {"_row_number": 3, "CODE": "NSE:XYZ"},
            {"_row_number": 4, "CODE": "NSE:QRS"},
        ]
        records = [
            {"exchange": "NSE", "symbol": "ABC", "series": "EQ", "trade_date": date(2026, 12, 24)},
            {"exchange": "NSE", "symbol": "XYZ", "series": "EQ", "trade_date": date(2026, 12, 28)},
            {"exchange": "NSE", "symbol": "XYZ", "series": "BE", "trade_date": date(2026, 12, 28)},
            {"exchange": "NSE", "symbol": "QRS", "series": "EQ", "trade_date": date(2026, 12, 28)},
        ]
        result = audit_watchlist_eod(rows, records)
        self.assertTrue(result["mixed_trade_dates"])
        self.assertEqual(result["counts"]["ambiguous"], 1)
        self.assertEqual(result["status"], "INCOMPLETE")


class OwnershipTests(unittest.TestCase):
    def test_shareholder_group_candidates_cover_bse_taxonomy_members(self):
        self.assertEqual(
            shareholder_group("ShareholdingAsAPercentageOfTotalNumberOfShares",
                              [{"member": "in-bse-shp:OtherIndianShareholdersMember"}]),
            "other_indian_shareholders_candidate",
        )
        self.assertEqual(
            shareholder_group("ShareholdingAsAPercentageOfTotalNumberOfShares",
                              [{"member": "in-bse-shp:PromoterAndPromoterGroupMember"}]),
            "promoter_promoter_group",
        )
        self.assertEqual(
            shareholder_group("ShareholdingAsAPercentageOfTotalNumberOfShares",
                              [{"member": "in-bse-shp:ForeignPortfolioInvestorMember"}]),
            "foreign_institutional",
        )
        self.assertEqual(
            shareholder_group("ShareholdingAsAPercentageOfTotalNumberOfShares",
                              [{"member": "in-bse-shp:AlternativeInvestmentFundsMember"}]),
            "domestic_institutional_candidate",
        )
        self.assertEqual(
            shareholder_group("ShareholdingAsAPercentageOfTotalNumberOfShares",
                              [{"member": "in-bse-shp:ProvidentFundsOrPensionFundsMember"}]),
            "domestic_institutional_candidate",
        )
        self.assertEqual(
            shareholder_group("ShareholdingAsAPercentageOfTotalNumberOfShares",
                              [{"member": "in-bse-shp:IndianMember"}]),
            "indian_shareholding_aggregate_candidate",
        )
        cases = {
            "in-bse-shp:OthersIndianShareholders_Context15": "other_indian_shareholders_candidate",
            "in-bse-shp:BodiesCorporateMember": "bodies_corporate_candidate",
            "in-bse-shp:ForeignDirectInvestmentMember": "foreign_direct_investment_candidate",
            "in-bse-shp:NonResidentIndiansMember": "non_resident_indian_candidate",
            "in-bse-shp:InvestorEducationAndProtectionFundMember": "investor_education_protection_fund_candidate",
            "in-bse-shp:CustodianOrDRHolderMember": "custodian_or_depository_receipt_holder_candidate",
            "in-bse-shp:OtherNonInstitutionsMember": "other_non_institutions_candidate",
            "in-bse-shp:NonInstitutionsMember": "non_institutions_candidate",
            "in-bse-shp:UnitTrustOfIndiaMember": "mutual_funds",
            "in-bse-shp:InstitutionsDomesticMember": "domestic_institutional_candidate",
            "in-bse-shp:InstitutionsForeignMember": "foreign_institutional_candidate",
            "in-bse-shp:OtherInstitutionsForeignMember": "foreign_institutional_candidate",
        }
        for member, expected in cases.items():
            with self.subTest(member=member):
                self.assertEqual(
                    shareholder_group("ShareholdingAsAPercentageOfTotalNumberOfShares",
                                      [{"member": member}]),
                    expected,
                )

    SAMPLE = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance">
<context id="q"><entity><identifier scheme="test">INE12345</identifier></entity><period><instant>2026-09-30</instant></period><scenario><explicitMember dimension="HolderAxis">PromoterAndPromoterGroup</explicitMember></scenario></context>
<unit id="pure"><measure>pure</measure></unit>
<ShareholdingPercentage contextRef="q" unitRef="pure" decimals="2">55.25</ShareholdingPercentage>
</xbrl>"""

    def test_ownership_percentage_filter_excludes_unrelated_financial_percentages(self):
        result = extract_shareholding_xbrl(
            b"""<xbrl xmlns="http://www.xbrl.org/2003/instance">
            <context id="c"><entity><identifier scheme="test">INE12345</identifier></entity>
            <period><instant>2026-09-30</instant></period></context>
            <unit id="pure"><measure>pure</measure></unit>
            <PercentageOfBoardApprovedLimits contextRef="c" unitRef="pure">1</PercentageOfBoardApprovedLimits>
            <PercentageOfTotalVotingRights contextRef="c" unitRef="pure">42.5</PercentageOfTotalVotingRights>
            </xbrl>""",
            {"INE12345"},
        )
        candidates = {fact["concept"]: fact["is_percentage_concept_candidate"]
                      for fact in result["facts"]}
        self.assertFalse(candidates["percentageofboardapprovedlimits"])
        self.assertTrue(candidates["percentageoftotalvotingrights"])

    def test_extracts_but_does_not_auto_enable_ownership_scoring(self):
        result = extract_shareholding_xbrl(self.SAMPLE, {"INE12345"})
        self.assertTrue(result["identity_valid"])
        self.assertEqual(result["facts"][0]["shareholder_group_candidate"], "promoter_promoter_group")
        self.assertFalse(result["eligible_for_ownership_scoring"])
        self.assertIn(
            "percentage_scale_and_unit_semantics_not_independently_verified",
            result["scoring_blockers"],
        )

    def test_rejects_mismatched_issuer(self):
        result = extract_shareholding_xbrl(self.SAMPLE, {"OTHER"})
        self.assertFalse(result["identity_valid"])

    def test_nse_session_does_not_warm_up_forbidden_homepage(self):
        from unittest.mock import Mock, patch
        from research_engine.ownership_sources import make_nse_session
        session = Mock()
        session.headers = {}
        with patch("research_engine.ownership_sources.requests.Session", return_value=session):
            result = make_nse_session()
        self.assertIs(result, session)
        session.get.assert_not_called()
        self.assertIn("User-Agent", session.headers)
        self.assertEqual(session.headers["Referer"], "https://www.nseindia.in/companies-listing/corporate-filings-shareholding-pattern")

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_nse_shareholding_index_is_blocked_without_permission_reference(self):
        from unittest.mock import Mock
        session = Mock()
        with patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": ""}):
            with self.assertRaises(PermissionError):
                fetch_shareholding_filing_index("ABC", session=session)
        session.get.assert_not_called()

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_nse_filing_index_requires_explicit_matching_symbol(self):
        from unittest.mock import Mock
        response = Mock()
        response.url = "https://www.nseindia.com/api/corporate-share-holdings-master"
        response.json.return_value = {"data": [
            {"symbol": "ABC", "xbrl": "https://nsearchives.nseindia.com/content/xbrl/abc.xml",
             "date": "28-Dec-2026"},
            {"symbol": "OTHER", "xbrl": "https://nsearchives.nseindia.com/content/xbrl/other.xml",
             "date": "28-Dec-2026"},
            {"xbrl": "https://nsearchives.nseindia.com/content/xbrl/unknown.xml",
             "date": "28-Dec-2026"},
        ]}
        session = Mock()
        session.get.return_value = response
        result = fetch_shareholding_filing_index("ABC", session=session)
        self.assertEqual(result["status"], "found")
        self.assertEqual(len(result["filings"]), 1)
        self.assertEqual(result["latest"]["symbol"], "ABC")

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_xbrl_downloader_rejects_untrusted_redirect_before_request(self):
        from unittest.mock import Mock
        response = Mock()
        response.status_code = 302
        response.headers = {"Location": "https://evil.example/steal.xml"}
        session = Mock()
        session.get.return_value = response
        with self.assertRaises(ValueError):
            download_shareholding_xbrl(
                {"xbrl_url": "https://nsearchives.nseindia.com/content/xbrl/abc.xml"},
                session=session,
            )
        self.assertEqual(session.get.call_count, 1)

    def test_xbrl_parser_accepts_verified_bse_scrip_code_entity_identifier(self):
        sample = b"""<?xml version="1.0"?>
        <xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
          xmlns:in-bse-shp="http://www.bseindia.com/xbrl/shp/2025-10-31/in-bse-shp">
          <xbrli:context id="c1">
            <xbrli:entity><xbrli:identifier scheme="http://www.bseindia.com">500325</xbrli:identifier></xbrli:entity>
            <xbrli:period><xbrli:instant>2026-09-30</xbrli:instant></xbrli:period>
          </xbrli:context>
          <xbrli:unit id="pure"><xbrli:measure>xbrli:pure</xbrli:measure></xbrli:unit>
          <in-bse-shp:PromoterShareholdingPercentage contextRef="c1" unitRef="pure" decimals="2">42.50</in-bse-shp:PromoterShareholdingPercentage>
        </xbrli:xbrl>"""
        result = extract_shareholding_xbrl(sample, {"500325"})
        self.assertTrue(result["identity_valid"])
        self.assertEqual(result["entity_ids"], ["500325"])
        self.assertEqual(len(result["facts"]), 1)
        self.assertTrue(result["facts"][0]["is_percentage_concept_candidate"])
        self.assertEqual(result["facts"][0]["raw_value"], "42.50")
        self.assertEqual(result["facts"][0]["unit"], ["xbrli:pure"])
        self.assertFalse(result["eligible_for_ownership_scoring"])
        wrong = extract_shareholding_xbrl(sample, {"INE002A01018"})
        self.assertFalse(wrong["identity_valid"])

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_xbrl_downloader_requires_xbrl_root_not_html(self):
        from unittest.mock import Mock
        response = Mock()
        response.status_code = 200
        response.url = "https://nsearchives.nseindia.com/content/xbrl/abc.xml"
        response.headers = {}
        response.iter_content.return_value = [b"<html><body>blocked</body></html>"]
        session = Mock()
        session.get.return_value = response
        with self.assertRaises(ValueError):
            download_shareholding_xbrl(
                {"xbrl_url": "https://nsearchives.nseindia.com/content/xbrl/abc.xml"},
                session=session,
            )


    def test_google_news_rss_url_is_free_and_query_encoded(self):
        url = build_google_news_rss_url("Reliance Industries & retail", recency="7d")
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.hostname, "news.google.com")
        self.assertIn("Reliance Industries & retail when:7d", query["q"][0])
        with self.assertRaises(ValueError):
            build_google_news_rss_url("")
        with self.assertRaises(ValueError):
            build_google_news_rss_url("RELIANCE", recency="365d")

    def test_rss_fetch_rejects_redirects_outside_allowlist(self):
        class FakeResponse:
            status_code = 302
            headers = {"Location": "https://evil.example/feed.xml"}
            url = "https://www.bseindia.com/data/xml/announcements.xml"
            closed = False
            def close(self):
                self.closed = True
        response = FakeResponse()
        with patch("research_engine.news.requests.get", return_value=response) as get:
            with self.assertRaises(ValueError):
                fetch_rss_feed("https://www.bseindia.com/data/xml/announcements.xml", "BSE")
        self.assertTrue(response.closed)
        self.assertEqual(get.call_count, 1)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_rss_fetch_parses_feed_and_closes_response(self):
        payload = b"""<?xml version="1.0"?>
        <rss version="2.0"><channel><title>Test</title>
        <item><title>Reliance announcement</title><link>https://www.bseindia.com/notice/1</link>
        <pubDate>Mon, 28 Dec 2026 10:00:00 GMT</pubDate></item>
        </channel></rss>"""
        class FakeResponse:
            status_code = 200
            headers = {}
            url = "https://www.bseindia.com/data/xml/announcements.xml"
            closed = False
            def raise_for_status(self):
                return None
            def iter_content(self, chunk_size=65536):
                yield payload
            def close(self):
                self.closed = True
        response = FakeResponse()
        with patch("research_engine.news.requests.get", return_value=response) as get:
            result = fetch_rss_feed("https://www.bseindia.com/data/xml/announcements.xml", "BSE")
        self.assertEqual(result["entries"][0]["title"], "Reliance announcement")
        self.assertEqual(result["source"], "BSE")
        self.assertTrue(response.closed)
        self.assertTrue(get.call_args.kwargs["stream"])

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

    def test_pledge_release_is_not_misclassified_as_pledge_creation_risk(self):
        result = classify_exchange_event(
            "Promoter pledge released after repayment",
            "", issuer_verified=True, source_type="NSE"
        )
        self.assertEqual(result["event_type"], "promoter_pledge_release")
        self.assertEqual(result["treatment"], "risk_reduction_candidate")

    def test_promoter_sale_requires_review_not_automatic_negative_score(self):
        result = classify_exchange_event(
            "Promoter group sells 2 percent stake",
            "", issuer_verified=True, source_type="BSE"
        )
        self.assertEqual(result["event_type"], "promoter_stake_sale")
        self.assertEqual(result["treatment"], "needs_review")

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

    def test_financial_metrics_reconcile_with_ril_fy2025_26_consolidated_report(self):
        # Source: https://www.ril.com/ar2025-26/RIL_IAR%202026.pdf
        # RIL Integrated Annual Report 2025-26, Consolidated Financial
        # Statements, printed pages 196-201. All monetary values are INR crore.
        # ROE uses owners' PAT / average owners' equity; ROCE uses EBIT /
        # average capital employed (total assets less current liabilities).
        metrics = calculate_financial_metrics_from_facts(
            revenue=1075675,
            pat=95754,
            average_equity=873615,
            ebit=150223,
            capital_employed=1566635,
            operating_cash_flow=192113,
            total_debt=374421,
            total_equity=1085866,
            promoter_pledge_pct=None,
            pat_attributable_to_owners=80775,
            previous_revenue=980136,
            previous_pat=81309,
            ebitda=207911,
            average_total_assets=2064130.5,
            current_assets=594249,
            current_liabilities=541254,
            finance_costs=27061,
            capital_expenditure=122916,
            statement_basis="CONSOLIDATED",
            currency_unit="INR_CRORE",
            period_type="ANNUAL",
            growth_basis="YOY",
        )
        self.assertEqual(metrics["statement_basis"], "CONSOLIDATED")
        self.assertEqual(metrics["currency_unit"], "INR_CRORE")
        self.assertEqual(metrics["period_type"], "ANNUAL")
        self.assertEqual(metrics["growth_basis"], "YOY")
        self.assertAlmostEqual(metrics["revenue_growth"], 0.0974752483, places=7)
        self.assertAlmostEqual(metrics["pat_growth"], 0.1776556101, places=7)
        self.assertAlmostEqual(metrics["roe"], 0.0924606377, places=7)
        self.assertAlmostEqual(metrics["roce"], 0.0958889595, places=7)
        self.assertAlmostEqual(metrics["operating_cash_to_pat"], 2.0063182739, places=7)
        self.assertAlmostEqual(metrics["debt_to_equity"], 0.3448132643, places=7)
        self.assertAlmostEqual(metrics["ebitda_margin"], 0.1932842169, places=7)
        self.assertAlmostEqual(metrics["roa"], 0.0463895088, places=7)
        self.assertAlmostEqual(metrics["current_ratio"], 1.0979115166, places=7)
        self.assertAlmostEqual(metrics["interest_coverage"], 5.5512730498, places=7)
        self.assertEqual(metrics["free_cash_flow"], 69197)
        self.assertEqual(metrics["roe_basis"], "owners_pat_over_average_owner_equity")
        self.assertIsNone(metrics["promoter_pledge_pct"])
        balance = validate_balance_sheet_equation(2178140, 1085866, 1092274)
        self.assertTrue(balance["valid"])
        self.assertEqual(balance["difference"], 0)
        self.assertFalse(validate_balance_sheet_equation(2178140, 1085866, 1092273)["valid"])

    def test_fact_ratio_calculator_rejects_non_normalized_currency_or_basis(self):
        common = dict(
            revenue=100, pat=10, average_equity=100, ebit=20,
            capital_employed=200, operating_cash_flow=12, total_debt=20,
            total_equity=100, statement_basis="CONSOLIDATED",
            period_type="ANNUAL",
        )
        with self.assertRaises(ValueError):
            calculate_financial_metrics_from_facts(**common, currency_unit="INR")
        with self.assertRaises(ValueError):
            calculate_financial_metrics_from_facts(**{**common, "statement_basis": "MIXED"},
                                                   currency_unit="INR_CRORE")

    def test_growth_and_ratios_do_not_use_nonpositive_denominators(self):
        values = calculate_financial_metrics(
            {"revenue": 10, "pat": 2, "total_equity": -5},
            {"revenue": -10, "pat": 0},
        )
        self.assertIsNone(values["revenue_growth"])
        self.assertIsNone(values["pat_growth"])
        self.assertIsNone(values["debt_to_equity"])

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

    def test_promoter_pledge_is_reported_as_percent_not_fraction(self):
        result = calculate_financial_metrics(
            {"pledged_promoter_shares": 10, "promoter_shares": 40}
        )
        self.assertEqual(result["promoter_pledge_pct"], 25.0)

    def test_invalid_promoter_pledge_ratio_is_not_reported(self):
        result = calculate_financial_metrics(
            {"pledged_promoter_shares": 60, "promoter_shares": 40}
        )
        self.assertIsNone(result["promoter_pledge_pct"])

    def test_invalid_missing_component_weight_is_rejected(self):
        with self.assertRaises(ValueError):
            score_opportunity({"business_quality": 80},
                              {"business_quality": 1, "growth_reinvestment": -1})

    def test_insufficient_data_guardrail(self):
        result = score_opportunity({"business_quality": 80, "growth_reinvestment": 70})
        self.assertEqual(result["status"], "INSUFFICIENT_DATA")
        self.assertIsNone(result["score"])

    def test_rejects_out_of_range_score(self):
        with self.assertRaises(ValueError):
            score_opportunity({"business_quality": 101})
        with self.assertRaises(ValueError):
            score_opportunity({"business_quality": 80}, weights={"business_quality": 0})

    def test_company_type_metric_sets_are_distinct(self):
        bank = validate_peer_comparability("banks", ["ROA", "NIM"])
        nbfc = validate_peer_comparability("nbfcs", ["ROA", "ROE"])
        self.assertNotEqual(bank["required_metrics"], nbfc["required_metrics"])
        self.assertFalse(bank["comparable"])


class MacroAndStorageTests(unittest.TestCase):

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_official_download_validates_redirect_before_following(self):
        from unittest.mock import patch
        class Redirect:
            status_code = 302
            headers = {"Location": "https://evil.example/steal"}
            content = b""
            def close(self):
                return None
        with patch("research_engine.source_catalog.requests.get", return_value=Redirect()) as request:
            with self.assertRaises(ValueError):
                download_official_file("https://nsearchives.nseindia.com/content/cm/file.csv")
        self.assertEqual(request.call_count, 1)

    def test_nse_automated_download_is_blocked_without_permission_reference(self):
        with patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": ""}):
            with patch("research_engine.source_catalog.requests.get") as request:
                with self.assertRaises(PermissionError):
                    download_official_file("https://nsearchives.nseindia.com/content/cm/file.csv")
        request.assert_not_called()

    def test_nse_catalogue_download_is_blocked_without_permission_reference(self):
        with patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": ""}):
            with patch("research_engine.source_catalog.requests.get") as request:
                with self.assertRaises(PermissionError):
                    download_latest_nse_catalogue_report("sme_eod", date(2026, 12, 28), 10)
        request.assert_not_called()

    def test_official_download_rejects_nonstandard_ports(self):
        with self.assertRaises(ValueError):
            validate_official_download_url("https://nsearchives.nseindia.com:8080/file.csv")

    def test_public_data_redirect_is_validated_before_following(self):
        from unittest.mock import patch
        class Redirect:
            status_code = 302
            headers = {"Location": "https://evil.example/data.csv"}
            def close(self):
                return None
        with patch("research_engine.macro_data.requests.get", return_value=Redirect()) as request:
            with self.assertRaises(ValueError):
                fetch_public_csv("https://api.data.gov.in/resource/example")
        self.assertEqual(request.call_count, 1)

    def test_public_data_url_rejects_nonstandard_port(self):
        with self.assertRaises(ValueError):
            validate_public_data_url("https://api.data.gov.in:8443/resource/example")

    def test_current_amfi_portal_host_is_allowlisted(self):
        validate_public_data_url("https://portal.amfiindia.com/spages/NAVAll.txt")
    def test_only_official_https_hosts_allowed(self):
        validate_public_data_url("https://api.data.gov.in/resource/example")
        validate_public_data_url("https://portal.amfiindia.com/spages/NAVAll.txt")
        validate_public_data_url("https://data.rbi.org.in/data.csv")
        with self.assertRaises(ValueError):
            validate_public_data_url("http://api.data.gov.in/resource/example")
        with self.assertRaises(ValueError):
            validate_public_data_url("https://example.org/data.csv")
        with self.assertRaises(ValueError):
            validate_public_data_url("https://amfiindia.com.evil.example/data.csv")
        with self.assertRaises(ValueError):
            validate_public_data_url("https://api.data.gov.in:8443/resource/example")
        with self.assertRaises(ValueError):
            validate_public_data_url("https://user:password@api.data.gov.in/resource/example")

    def test_amfi_nav_parser_does_not_label_nav_as_ownership_or_flows(self):
        result = parse_amfi_nav_text(
            b"12345;INF000000001;INF000000002;Example Equity Fund;Direct Plan;Growth Option;123.456;28-Dec-2026\n"
        )
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["data_type"], "scheme_nav_not_fii_dii_or_stock_ownership")
        self.assertEqual(result["rows"][0]["scheme_name"], "Example Equity Fund")
        self.assertEqual(result["rows"][0]["plan"], "Direct Plan")
        self.assertEqual(result["rows"][0]["option"], "Growth Option")
        self.assertEqual(result["rows"][0]["nav"], 123.456)
        self.assertEqual(result["rows"][0]["date"], "28-Dec-2026")

    def test_csv_import_preserves_source_and_columns(self):
        result = parse_public_csv(b"Date,Value\n2026-12-28,6.5\n", "RBI DBIE")
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["source"], "RBI DBIE")

    def test_official_excel_import_preserves_sheet_fields(self):
        import io
        import pandas as pd
        buffer = io.BytesIO()
        pd.DataFrame([{"Period": "2026-Q3", "Value": 123.45}]).to_excel(buffer, index=False)
        result = parse_public_excel(buffer.getvalue(), "RBI DBIE")
        self.assertEqual(result["status"], "parsed")
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["rows"][0]["Period"], "2026-Q3")
        self.assertAlmostEqual(result["rows"][0]["Value"], 123.45)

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

    def test_security_master_snapshots_are_immutable_and_reconstructable(self):
        connection = connect(":memory:")
        old = {
            "exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
            "series": "SM", "isin": "INEOLD000001",
            "observed_on": date(2026, 11, 4), "effective_from": date(2024, 1, 1),
            "date_basis": "official_exchange_effective_dates", "raw_fields": {"token": "1"},
        }
        new = {
            "exchange": "NSE", "segment": "SME", "symbol": "ORIANA",
            "series": "SM", "isin": "INENEW000001",
            "observed_on": date(2026, 11, 7), "raw_fields": {"token": "2"},
        }
        result = insert_security_master_snapshots(connection, [old, old, new, {"symbol": "BAD"}])
        self.assertEqual(result, {"inserted": 2, "skipped": 2})
        loaded = load_security_master_snapshots(connection, "NSE", "ORIANA")
        self.assertEqual([row["isin"] for row in loaded], ["INEOLD000001", "INENEW000001"])
        self.assertEqual(loaded[0]["raw_fields"]["token"], "1")
        self.assertEqual(loaded[0]["effective_from"], date(2024, 1, 1))
        self.assertEqual(loaded[0]["date_basis"], "official_exchange_effective_dates")
        history = build_effective_security_history(loaded)
        # Preserve the official interval, but close it before the first
        # unverified transition and quarantine the new identity.
        self.assertEqual(history["date_basis"], "official_start_inferred_end_due_unverified_transition")
        self.assertEqual(len(history["records"]), 1)
        self.assertEqual(history["records"][0].effective_from, date(2024, 1, 1))
        self.assertEqual(history["records"][0].effective_to, date(2026, 11, 6))
        self.assertEqual(
            history["ambiguous_observations"][0]["reason"],
            "mixed_official_and_inferred_identities",
        )



class SecurityMasterAndSourceCatalogueTests(unittest.TestCase):
    def test_invalid_nse_dummy_isin_is_retained_raw_but_not_matched(self):
        payload = (
            "FinInstrmId|TckrSymb|SctySrs|FinInstrmNm|ISIN|ListgDt|RmvlDt|DelFlg\n"
            "14747|011NSETEST|EQ|NSE Test Security|DUMMYSAN005|1364688000|0|N\n"
        ).encode()
        rows = parse_security_master_csv(payload, "NSE", date(2026, 12, 28))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["isin"], "")
        self.assertEqual(rows[0]["isin_raw"], "DUMMYSAN005")
        self.assertFalse(rows[0]["isin_valid"])
        self.assertTrue(is_valid_isin("INE002A01018"))
        self.assertFalse(is_valid_isin("DUMMYSAN005"))
        result = reconcile_watchlist_security({"CODE": "NSE:011NSETEST"}, rows)
        self.assertEqual(result["status"], "unverified")

    def test_security_master_csv_gzip_and_effective_date_parsing(self):
        import gzip
        csv_payload = b"TradgStartDt,TckrSymb,SctySrs,ISIN,FinInstrmId\n2026-01-01,GGBL,SM,INE0R8C01018,\n"
        parsed = parse_security_master_csv(gzip.compress(csv_payload), "NSE")
        self.assertEqual(parsed[0]["symbol"], "GGBL")
        self.assertEqual(parsed[0]["segment"], "SME")
        self.assertEqual(parsed[0]["isin"], "INE0R8C01018")

    def test_security_master_parser_detects_pipe_delimited_mii_file(self):
        payload = (
            "FinInstrmId|TckrSymb|SctySrs|FinInstrmNm|ISIN\n"
            "12345|GGBL|SM|GGBL LIMITED|INE0R8C01018"
        ).encode()
        parsed = parse_security_master_csv(payload, "NSE", date(2026, 12, 28))
        self.assertEqual(parsed[0]["symbol"], "GGBL")
        self.assertEqual(parsed[0]["segment"], "SME")
        self.assertEqual(parsed[0]["isin"], "INE0R8C01018")
        self.assertEqual(parsed[0]["observed_on"], date(2026, 12, 28))

    def test_security_master_normalizes_st_series_as_sme(self):
        payload = (
            "TckrSymb|SctySrs|ISIN|ListgDt\n"
            "STOCKX|ST|INE000A01001|1767225600"
        ).encode()
        parsed = parse_security_master_csv(payload, "NSE", date(2026, 12, 28))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["segment"], "SME")
        self.assertEqual(parsed[0]["series"], "ST")

    def test_mii_epoch_listing_and_removal_dates_are_parsed_without_dateutil_guessing(self):
        payload = "\n".join([
            "FinInstrmId|TckrSymb|SctySrs|ISIN|ListgDt|RmvlDt|DelFlg|SctyStsNrmlMkt|ElgbltyNrmlMkt",
            "12345|GGBL|SM|INE0R8C01018|1767225600|0|N|6|1",
            "12346|OLD|EQ|INE000A01001|1704067200|1798761600|Y|0|0",
        ]).encode()
        parsed = parse_security_master_csv(payload, "NSE", date(2026, 12, 28))
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["effective_from"], date(2026, 1, 1))
        self.assertIsNone(parsed[0]["effective_to"])
        self.assertFalse(parsed[0]["is_deleted"])
        self.assertEqual(parsed[0]["normal_market_status_raw"], "6")
        self.assertTrue(parsed[1]["is_deleted"])
        self.assertEqual(parsed[1]["effective_to"], date(2027, 1, 1))

    def test_mii_epoch_milliseconds_are_parsed_as_utc_dates(self):
        payload = "\n".join([
            "TckrSymb|SctySrs|ISIN|ListgDt|RmvlDt",
            "GGBL|SM|INE0R8C01018|1767225600000|0",
        ]).encode()
        parsed = parse_security_master_csv(payload, "NSE", date(2026, 12, 28))
        self.assertEqual(parsed[0]["effective_from"], date(2026, 1, 1))
        self.assertIsNone(parsed[0]["effective_to"])

    def test_isin_validation_checks_iso_6166_check_digit(self):
        self.assertTrue(is_valid_isin("INE0R8C01018"))
        self.assertTrue(is_valid_isin("INE002A01018"))
        self.assertFalse(is_valid_isin("INE0R8C01019"))
        self.assertFalse(is_valid_isin("INE0R8C0101X"))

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
            {"exchange": "NSE", "symbol": "GGBL", "segment": "SME",
             "scrip_code": "24439", "isin": "INE0R8C01018"},
            {"exchange": "NSE", "symbol": "TAC", "segment": "SME",
             "scrip_code": "10001", "isin": "INE002A01018"},
            {"exchange": "NSE", "symbol": "TAC", "segment": "SME",
             "scrip_code": "10002", "isin": "INE040A01034"},
        ]
        audit = audit_watchlist_against_master(rows, master)
        self.assertEqual(audit["counts"]["matched"], 1)
        self.assertEqual(audit["counts"]["ambiguous"], 1)

    def test_watchlist_master_row_without_valid_isin_is_unverified(self):
        result = reconcile_watchlist_security(
            {"CODE": "NSE:SME:GGBL"},
            [{"exchange": "NSE", "symbol": "GGBL", "segment": "SME",
              "scrip_code": "24439", "isin": ""}],
        )
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["candidate_count"], 1)



    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_daily_reports_api_selects_sme_file_and_validates_payload(self):
        from unittest.mock import patch
        import json

        class Response:
            status_code = 200
            url = "https://www.nseindia.com/api/daily-reports?key=sme"
            headers = {"Content-Length": "250"}
            def __init__(self, payload):
                self.payload = json.dumps(payload).encode()
            def raise_for_status(self):
                return None
            def iter_content(self, chunk_size):
                return iter([self.payload])
            def close(self):
                return None

        metadata = {"CurrentDay": [{
            "displayName": "SME - Bhavcopy file (csv)",
            "fileKey": "SME-BHAVCOPY-CSV",
            "tradingDate": "24-Dec-2026",
            "filePath": "https://nsearchives.nseindia.com//content/sme/",
            "fileActlName": "sme24122026.csv",
        }], "PreviousDay": []}
        payload = b"SYMBOL,SERIES,DATE1\\nGGBL,SM,24-Dec-2026"
        with patch("research_engine.source_catalog.requests.get", return_value=Response(metadata)) as request:
            with patch("research_engine.source_catalog.download_official_file", return_value=payload):
                result = download_nse_daily_report("sme_eod", date(2026, 12, 28), 10)
        self.assertEqual(result["trade_date"], "2026-12-24")
        self.assertEqual(result["file_key"], "SME-BHAVCOPY-CSV")
        self.assertIn("sme24122026.csv", result["url"])
        self.assertIn("key=sme", request.call_args.args[0])
        self.assertFalse(request.call_args.kwargs["allow_redirects"])

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_daily_reports_api_rejects_untrusted_redirect(self):
        from unittest.mock import patch

        class Response:
            status_code = 302
            url = "https://www.nseindia.com/api/daily-reports?key=sme"
            headers = {"Location": "https://evil.example/redirect"}
            def raise_for_status(self):
                return None
            def close(self):
                return None

        with patch("research_engine.source_catalog.requests.get", return_value=Response()) as request:
            with self.assertRaises(ValueError):
                download_nse_daily_report("sme_eod", date(2026, 12, 28), 10)
        self.assertEqual(request.call_count, 1)

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_daily_reports_api_selects_nse_security_master_not_bse_exclusive(self):
        from unittest.mock import patch
        import gzip
        import json

        class Response:
            status_code = 200
            url = "https://www.nseindia.com/api/daily-reports?key=CM"
            headers = {}
            def __init__(self, payload):
                self.payload = json.dumps(payload).encode()
            def raise_for_status(self):
                return None
            def iter_content(self, chunk_size):
                return iter([self.payload])
            def close(self):
                return None

        metadata = {"CurrentDay": [
            {"displayName": "CM - MII - Security File (.gz) (NSE Listed securities)",
             "fileKey": "CM-MII-SECURITY-FILE",
             "tradingDate": "28-Dec-2026",
             "filePath": "https://nsearchives.nseindia.com//content/cm/",
             "fileActlName": "NSE_CM_security_28122026.csv.gz"},
            {"displayName": "CM - MII - Security File (.gz) (NSE Listed and BSE Exclusive securities)",
             "fileKey": "CM-MII-SECURITY-FILE-INTEROP",
             "tradingDate": "28-Dec-2026",
             "filePath": "https://nsearchives.nseindia.com//content/cm/",
             "fileActlName": "NSE_CM_security_interop_28122026.csv.gz"},
        ], "PreviousDay": []}
        payload = gzip.compress(b"FinInstrmId|TckrSymb|SctySrs|ISIN\\n1|GGBL|SM|INE0R8C01018")
        with patch("research_engine.source_catalog.requests.get", return_value=Response(metadata)):
            with patch("research_engine.source_catalog.download_official_file", return_value=payload) as download:
                result = download_nse_daily_report("security_master", date(2026, 12, 28), 10)
        self.assertEqual(result["file_key"], "CM-MII-SECURITY-FILE")
        self.assertNotIn("interop", result["url"])
        self.assertEqual(result["validation"]["format"], "gzip_csv")
        download.assert_called_once()

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_latest_catalogue_download_selects_dated_sme_report(self):
        from unittest.mock import patch
        class Response:
            content = b'<html><a href="https://nsearchives.nseindia.com/content/sme/sme24122026.csv">SME - Bhavcopy file (csv)</a></html>'
            def raise_for_status(self):
                return None
        payload = b"SYMBOL,SERIES,DATE1\\nGGBL,SM,24-Dec-2026"
        with patch("research_engine.source_catalog.requests.get", return_value=Response()):
            with patch("research_engine.source_catalog.download_official_file", return_value=payload):
                result = download_latest_nse_catalogue_report("sme_eod", date(2026, 12, 28), 10)
        self.assertEqual(result["trade_date"], "2026-12-24")
        self.assertIn("sme24122026.csv", result["url"])

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_latest_catalogue_download_prefers_nse_listed_security_master(self):
        from unittest.mock import patch
        import gzip
        class Response:
            content = (
                b'<html>'
                b'<a href="https://nsearchives.nseindia.com/content/cm/NSE_CM_security_28122026.csv.gz">CM - MII - Security File (.gz) (NSE Listed securities)</a>'
                b'<a href="https://nsearchives.nseindia.com/content/cm/NSE_CM_security_28122026_bse.csv.gz">CM - MII - Security File (.gz) (NSE Listed and BSE Exclusive securities)</a>'
                b'</html>'
            )
            def raise_for_status(self):
                return None
        payload = gzip.compress(b"FinInstrmId,TckrSymb,SctySrs,ISIN\\n1,GGBL,SM,INE0R8C01018")
        with patch("research_engine.source_catalog.requests.get", return_value=Response()):
            with patch("research_engine.source_catalog.download_official_file", return_value=payload) as download:
                result = download_latest_nse_catalogue_report("security_master", date(2026, 12, 28), 10)
        self.assertEqual(result["trade_date"], "2026-12-28")
        self.assertIn("NSE_CM_security_28122026.csv.gz", result["url"])
        self.assertNotIn("_bse", result["url"])
        download.assert_called_once()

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

    @patch.dict("os.environ", {"NSE_AUTOMATION_PERMISSION_REFERENCE": "unit-test-only"})
    def test_bse_automation_is_disabled_pending_terms_or_licence(self):
        with self.assertRaises(ValueError):
            validate_official_download_url("https://www.bseindia.com/download/BhavCopy/file.zip")
        validate_official_download_url("https://nsearchives.nseindia.com/content/cm/file.zip")


class DeliveryDataTests(unittest.TestCase):
    def test_delivery_file_join_uses_security_and_date(self):
        bhav = parse_bhavcopy_csv(
            "TradDt,TckrSymb,SctySrs,ISIN,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n2026-12-24,GGBL,SM,INE0R8C01018,120,140,118,135,1000",
            "NSE"
        )
        delivery = parse_bhavcopy_csv(
            "TradDt,TckrSymb,SctySrs,ISIN,DlvryQty\n2026-12-24,GGBL,SM,INE0R8C01018,400",
            "NSE"
        )
        result = enrich_with_delivery(bhav, delivery)
        self.assertEqual(result["rows"][0]["delivery_status"], "matched")
        self.assertEqual(result["rows"][0]["delivery_pct"], 40.0)
        self.assertEqual(result["missing"], [])


class MacroApiTests(unittest.TestCase):
    def test_macro_csv_redirects_are_revalidated_and_streamed(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        good = SimpleNamespace(
            raise_for_status=lambda: None,
            url="https://data.rbi.org.in/file.csv",
            headers={"Content-Length": "7"},
            iter_content=lambda chunk_size: iter([b"Date,1", b"\n"]),
            close=lambda: None,
        )
        with patch("research_engine.macro_data.requests.get", return_value=good) as get:
            payload = fetch_public_csv("https://dbie.rbi.org.in/file.csv")
        self.assertEqual(payload, b"Date,1\n")
        self.assertTrue(get.call_args.kwargs["stream"])

    def test_macro_csv_rejects_unapproved_redirect_host(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        bad = SimpleNamespace(
            status_code=200,
            raise_for_status=lambda: None,
            url="https://example.org/steal.csv",
            headers={}, iter_content=lambda chunk_size: iter([b"x"]),
            close=lambda: None,
        )
        with patch("research_engine.macro_data.requests.get", return_value=bad):
            with self.assertRaises(ValueError):
                fetch_public_csv("https://dbie.rbi.org.in/file.csv")

    def test_data_gov_in_resource_uses_operator_supplied_key_and_validates_schema(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        response = SimpleNamespace(
            status_code=200, headers={}, close=lambda: None,
            raise_for_status=lambda: None,
            url="https://api.data.gov.in/resource/test-resource",
            json=lambda: {"total": 1, "count": 1, "records": [{"Date": "2026-12-28"}]}
        )
        with patch("research_engine.macro_data.requests.get", return_value=response) as get:
            result = fetch_data_gov_in_resource(
                "https://api.data.gov.in/resource/test-resource", "test-api-key-1234"
            )
        self.assertEqual(result["count"], 1)
        self.assertEqual(get.call_args.kwargs["params"]["api-key"], "test-api-key-1234")

    def test_data_gov_in_redirects_are_rejected_without_following(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        response = SimpleNamespace(
            status_code=302, headers={"Location": "https://evil.example/resource"},
            close=lambda: None,
        )
        with patch("research_engine.macro_data.requests.get", return_value=response) as get:
            with self.assertRaises(ValueError):
                fetch_data_gov_in_resource(
                    "https://api.data.gov.in/resource/test-resource", "test-api-key-1234"
                )
        self.assertEqual(get.call_count, 1)


class IssuerMatchingTests(unittest.TestCase):
    ISSUERS = [
        {"CODE": "NSE:APLLTD", "COMPANY": "Alembic Pharmaceuticals Limited", "ALIASES": ["Alembic Pharma", "Alembic"]},
        {"CODE": "NSE:AGI", "COMPANY": "AGI Greenpac Limited", "ALIASES": ["AGI", "AGI Greenpac", "HSIL"]},
        {"CODE": "NSE:IGL", "COMPANY": "Indraprastha Gas Limited", "ALIASES": ["IGL"]},
        {"CODE": "NSE:SAIL", "COMPANY": "Steel Authority of India Limited", "ALIASES": ["SAIL"]},
    ]

    def test_apl_apollo_does_not_match_alembic_pharma(self):
        result = match_article_to_issuer(
            {"title": "Tata Steel-APL Apollo deal: how the transaction is structured"},
            self.ISSUERS,
        )
        self.assertNotEqual(result["status"], "VERIFIED")

    def test_agi_infra_and_igl_spirits_do_not_match_short_aliases(self):
        a = match_article_to_issuer({"title": "Listing of AGI Infra securities"}, self.ISSUERS)
        i = match_article_to_issuer({"title": "IGL Spirits lists on exchanges"}, self.ISSUERS)
        self.assertNotEqual(a["status"], "VERIFIED")
        self.assertNotEqual(i["status"], "VERIFIED")

    def test_exchange_symbol_and_company_metadata_can_verify(self):
        result = match_article_to_issuer(
            {"title": "Quarterly filing", "symbol": "APLLTD",
             "exchange": "NSE", "company": "Alembic Pharmaceuticals Limited",
             "source_type": "NSE"},
            self.ISSUERS,
        )
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["method"], "exchange_symbol")

    def test_short_common_ticker_in_general_text_is_not_verified(self):
        result = match_article_to_issuer({"title": "The ship may sail next week"}, self.ISSUERS)
        self.assertNotEqual(result["status"], "VERIFIED")

    def test_rss_summary_company_name_is_review_only_not_verified(self):
        result = match_article_to_issuer(
            {"title": "Market update", "summary": "Reliance Industries Limited announced a new project."},
            [{"CODE": "NSE:RELIANCE", "COMPANY": "Reliance Industries Limited"}],
        )
        self.assertEqual(result["status"], "REVIEW")
        self.assertEqual(result["alternatives"][0][1], "distinctive_name_text_review")

    def test_company_name_mentioned_in_editorial_body_is_review_only(self):
        result = match_article_to_issuer(
            {"title": "A competitor announces a new plant",
             "body": "The project may affect Alembic Pharmaceuticals Limited as a supplier."},
            self.ISSUERS,
        )
        self.assertEqual(result["status"], "REVIEW")
        self.assertEqual(result["alternatives"][0][1], "distinctive_name_text_review")


class PriceMetricTests(unittest.TestCase):
    def test_session_based_returns_sma_volume_and_delivery(self):
        from datetime import date, timedelta
        rows = []
        day = date(2026, 1, 1)
        while len(rows) < 60:
            if day.weekday() < 5:
                rows.append({
                    "trade_date": day, "close": 100 + len(rows),
                    "adjusted_close": 100 + len(rows), "volume": 1000,
                    "delivery_pct": 35,
                })
            day += timedelta(days=1)
        result = calculate_price_metrics(rows)
        self.assertEqual(result["sessions"], 60)
        self.assertAlmostEqual(result["daily_return"], 1 / 158)
        self.assertIsNotNone(result["sma20"])
        self.assertIsNotNone(result["sma50"])
        self.assertEqual(result["delivery_pct_latest"], 35)
        self.assertEqual(result["52w_status"], "REQUIRES_252_SPLIT_BONUS_ADJUSTED_SESSIONS")

    def test_mixed_raw_and_adjusted_prices_do_not_produce_false_technical_metrics(self):
        rows = [
            {"trade_date": "2026-12-23", "close": 100},
            {"trade_date": "2026-12-24", "close": 101, "adjusted_close": 101},
        ]
        result = calculate_price_metrics(rows)
        self.assertTrue(result["mixed_price_basis"])
        self.assertIsNone(result["daily_return"])
        self.assertIsNone(result["weekly_return"])

    def test_raw_prices_are_flagged_for_corporate_action_adjustment(self):
        rows = [{"trade_date": "2026-12-24", "close": 100, "volume": 10}]
        result = calculate_price_metrics(rows)
        self.assertIn("not adjusted", result["adjustment_warning"])

    def test_duplicate_trade_date_is_not_silently_deduplicated(self):
        rows = [
            {"trade_date": "2026-12-24", "close": 100},
            {"trade_date": "2026-12-24", "close": 101},
        ]
        result = calculate_price_metrics(rows)
        self.assertEqual(result["status"], "AMBIGUOUS_DUPLICATE_SESSIONS")


class ArticleExtractionTests(unittest.TestCase):
    def test_trafilatura_extracts_article_body_and_metadata(self):
        html = """<html><head><title>ABC wins a major contract</title>
        <meta name="author" content="Market Desk"></head><body>
        <nav>Home News Markets Login Subscribe</nav><article><h1>ABC wins a major contract</h1>
        <p>The company announced a multi-year contract to expand its manufacturing capacity.</p>
        <p>The project will be implemented in phases and includes supply, installation and maintenance.
        The company stated that execution will begin after the customer completes its site readiness review.
        Management expects the contract to contribute to revenue over the next several financial periods.</p>
        </article><footer>Copyright navigation privacy terms</footer></body></html>"""
        result = extract_article_html(html, "https://example.com/article")
        self.assertGreater(result["word_count"], 40)
        self.assertEqual(result["status"], "extracted")

    def test_article_url_rejects_http_and_private_ip(self):
        with self.assertRaises(ValueError):
            validate_public_article_url("http://example.com/article")
        with self.assertRaises(ValueError):
            validate_public_article_url("https://127.0.0.1/article")


class BacktestTests(unittest.TestCase):
    def test_blocks_survivorship_biased_universe(self):
        result = evaluate_point_in_time_signals([], {})
        self.assertEqual(result["status"], "BLOCKED_SURVIVORSHIP_BIAS")

    def test_entry_is_first_session_after_signal_not_same_day_close(self):
        history = {"NSE:ABC": [
            {"trade_date": "2026-01-01", "adjusted_close": 100},
            {"trade_date": "2026-01-02", "adjusted_close": 120},
            {"trade_date": "2026-01-03", "adjusted_close": 200},
        ]}
        signals = [{
            "stock_code": "NSE:ABC",
            "signal_timestamp_utc": "2026-01-01T10:00:00+00:00",
            "data_available_at_utc": "2026-01-01T09:59:00+00:00",
            "score": 90,
        }]
        result = evaluate_point_in_time_signals(
            signals, history, holding_sessions=2,
            historical_universe_includes_delisted=True
        )
        self.assertEqual(result["evaluated"], 1)
        self.assertEqual(result["outcomes"][0]["entry_date"], "2026-01-02")
        self.assertEqual(result["outcomes"][0]["exit_date"], "2026-01-03")
        self.assertAlmostEqual(result["outcomes"][0]["forward_return"], 200 / 120 - 1)
        self.assertEqual(result["adjustment_basis"], "unknown_from_price_history_input")
        self.assertIsNone(result["cash_dividend_adjustment_included"])
        self.assertEqual(
            result["outcomes"][0]["return_type"],
            "caller_supplied_adjusted_close_price_return_not_total_return",
        )

    def test_rejects_lookahead_missing_and_naive_timestamps(self):
        history = {"NSE:ABC": [
            {"trade_date": "2026-01-02", "adjusted_close": 120},
            {"trade_date": "2026-01-03", "adjusted_close": 200},
        ]}
        signals = [
            {"stock_code": "NSE:ABC", "signal_timestamp_utc": "2026-01-01T10:00:00+00:00",
             "data_available_at_utc": "2026-01-01T10:01:00+00:00"},
            {"stock_code": "NSE:ABC", "signal_timestamp_utc": "2026-01-01T10:00:00",
             "data_available_at_utc": "2026-01-01T09:00:00+00:00"},
            {"stock_code": "NSE:ABC", "signal_timestamp_utc": "2026-01-01T10:00:00+00:00"},
        ]
        result = evaluate_point_in_time_signals(
            signals, history, holding_sessions=1,
            historical_universe_includes_delisted=True
        )
        reasons = [item["reason"] for item in result["rejected"]]
        self.assertIn("lookahead_data", reasons)
        self.assertIn("naive_signal_timestamp_utc", reasons)
        self.assertIn("missing_data_available_at_utc", reasons)

    def test_rejects_duplicate_price_sessions_and_censors_short_history(self):
        duplicate_history = {"NSE:ABC": [
            {"trade_date": "2026-01-02", "adjusted_close": 120},
            {"trade_date": "2026-01-02", "adjusted_close": 121},
        ]}
        signal = [{
            "stock_code": "NSE:ABC",
            "signal_timestamp_utc": "2026-01-01T10:00:00+00:00",
            "data_available_at_utc": "2026-01-01T09:00:00+00:00",
        }]
        duplicate = evaluate_point_in_time_signals(
            signal, duplicate_history, holding_sessions=1,
            historical_universe_includes_delisted=True
        )
        self.assertEqual(duplicate["rejected"][0]["reason"], "duplicate_price_sessions")
        short = evaluate_point_in_time_signals(
            signal, {"NSE:ABC": [{"trade_date": "2026-01-02", "adjusted_close": 120}]},
            holding_sessions=2, historical_universe_includes_delisted=True
        )
        self.assertEqual(short["censored"][0]["reason"], "insufficient_forward_history")


class CorporateActionTests(unittest.TestCase):
    def test_one_for_five_subdivision_adjusts_pre_ex_date_prices(self):
        records = [
            {"trade_date": "2026-11-05", "close": 900, "open": 910, "high": 920, "low": 890},
            {"trade_date": "2026-11-06", "close": 180, "open": 181, "high": 184, "low": 178},
        ]
        actions = [{
            "action_id": "ORIANA_5_TO_1", "action_type": "subdivision",
            "ex_date": "2026-11-06", "old_shares": 1, "new_shares": 5,
            "source_url": "https://www.nseindia.com/filing.pdf",
        }]
        result = adjust_price_history_for_corporate_actions(records, actions)
        self.assertAlmostEqual(result["rows"][0]["adjusted_close"], 180)
        self.assertAlmostEqual(result["rows"][0]["adjusted_open"], 182)
        self.assertAlmostEqual(result["rows"][1]["adjusted_close"], 180)
        self.assertEqual(result["rows"][1]["adjustment_factor"], 1.0)

    def test_one_for_one_bonus_factor(self):
        result = adjust_price_history_for_corporate_actions(
            [{"trade_date": "2026-01-01", "close": 200}],
            [{"action_type": "bonus", "ex_date": "2026-01-02",
              "existing_shares": 1, "bonus_shares": 1,
              "source_url": "https://www.nseindia.com/bonus.pdf"}]
        )
        self.assertEqual(result["rows"][0]["adjusted_close"], 100)

    def test_cash_dividend_adjustment_reduces_pre_ex_date_close(self):
        result = adjust_price_history_for_corporate_actions(
            [{"trade_date": "2026-01-01", "close": 100},
             {"trade_date": "2026-01-02", "close": 95}],
            [{"action_type": "cash_dividend", "ex_date": "2026-01-02",
              "previous_close": 100, "dividend_per_share": 5,
              "source_url": "https://www.nseindia.com/dividend.pdf"}]
        )
        self.assertAlmostEqual(result["rows"][0]["adjusted_close"], 95)
        self.assertEqual(result["rows"][1]["adjusted_close"], 95)

    def test_rights_issue_uses_theoretical_ex_rights_price(self):
        result = adjust_price_history_for_corporate_actions(
            [{"trade_date": "2026-01-01", "close": 100}],
            [{"action_type": "rights_issue", "ex_date": "2026-01-02",
              "existing_shares": 1, "rights_shares": 1,
              "previous_close": 100, "subscription_price": 50,
              "source_url": "https://www.nseindia.com/rights.pdf"}]
        )
        self.assertAlmostEqual(result["rows"][0]["adjusted_close"], 75)

    def test_dividend_requires_verified_cash_amount_and_previous_close(self):
        with self.assertRaises(ValueError):
            adjust_price_history_for_corporate_actions(
                [{"trade_date": "2026-01-01", "close": 100}],
                [{"action_type": "dividend", "ex_date": "2026-01-02",
                  "cash_amount": 5, "source_url": "https://www.nseindia.com/dividend.pdf"}]
            )

    def test_reverse_split_allows_adjustment_factor_above_one(self):
        result = adjust_price_history_for_corporate_actions(
            [{"trade_date": "2026-01-01", "close": 100}],
            [{"action_type": "consolidation", "ex_date": "2026-01-02",
              "old_shares": 10, "new_shares": 1,
              "source_url": "https://www.nseindia.com/consolidation.pdf"}]
        )
        self.assertEqual(result["rows"][0]["adjusted_close"], 1000)

    def test_corporate_action_rejects_non_official_source_url(self):
        with self.assertRaises(ValueError):
            adjust_price_history_for_corporate_actions(
                [{"trade_date": "2026-01-01", "close": 100}],
                [{"action_type": "split", "ex_date": "2026-01-02",
                  "old_shares": 1, "new_shares": 5,
                  "source_url": "https://example.com/filing.pdf"}]
            )

    def test_reverse_split_can_raise_adjusted_historical_prices(self):
        result = adjust_price_history_for_corporate_actions(
            [{"trade_date": "2026-01-01", "close": 20}],
            [{"action_type": "consolidation", "ex_date": "2026-01-02",
              "old_shares": 5, "new_shares": 1,
              "source_url": "https://www.nseindia.com/consolidation.pdf"}]
        )
        self.assertAlmostEqual(result["rows"][0]["adjusted_close"], 100)

    def test_rights_issue_above_market_price_has_factor_above_one(self):
        result = adjust_price_history_for_corporate_actions(
            [{"trade_date": "2026-01-01", "close": 100}],
            [{"action_type": "rights_issue", "ex_date": "2026-01-02",
              "existing_shares": 1, "rights_shares": 1,
              "previous_close": 100, "subscription_price": 120,
              "source_url": "https://www.nseindia.com/rights.pdf"}]
        )
        self.assertAlmostEqual(result["rows"][0]["adjusted_close"], 110)

    def test_split_requires_source_ratio_and_ex_date(self):
        with self.assertRaises(ValueError):
            adjust_price_history_for_corporate_actions(
                [{"trade_date": "2026-01-01", "close": 100}],
                [{"action_type": "split", "old_shares": 1, "new_shares": 5}]
            )


class NSEReportResolverTests(unittest.TestCase):
    def test_documented_dated_nse_report_patterns(self):
        day = date(2026, 12, 24)
        self.assertEqual(
            build_nse_report_url("udiff_eod", day),
            "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20261224_F_0000.csv.zip"
        )
        self.assertEqual(
            build_nse_report_url("security_master", day),
            "https://nsearchives.nseindia.com/content/cm/NSE_CM_security_24122026.csv.gz"
        )
        self.assertTrue(build_nse_report_url("sme_eod", day).endswith("/sme24122026.csv"))

    def test_report_payload_validator_rejects_html_and_checks_archive_content(self):
        with self.assertRaises(ValueError):
            validate_nse_report_payload("security_master", b"<html>denied</html>")
        import gzip, io, zipfile
        gzip_payload = gzip.compress(b"FinInstrmId,TckrSymb,SctySrs,ISIN\\n1,GGBL,SM,INE0R8C01018")
        self.assertEqual(validate_nse_report_payload("security_master", gzip_payload)["format"], "gzip_csv")
        with self.assertRaises(ValueError):
            validate_nse_report_payload("security_master", b"not a gzip file")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("data.csv", "TradDt,TckrSymb,SctySrs,ISIN,ClsPric\n2026-12-24,GGBL,SM,INE000A01000,10")
        result = validate_nse_report_payload("udiff_eod", buf.getvalue())
        self.assertEqual(result["format"], "zip_csv")


    def test_public_pdf_download_follows_only_allowlisted_redirects(self):
        payload = b"%PDF-1.4\\nfixture"
        class FakeResponse:
            def __init__(self, status_code, url, headers=None, content=None):
                self.status_code = status_code
                self.url = url
                self.headers = headers or {}
                self.content = content or b""
                self.closed = False
            def raise_for_status(self):
                return None
            def iter_content(self, chunk_size=65536):
                yield self.content
            def close(self):
                self.closed = True
        redirect = FakeResponse(
            302, "https://www.ril.com/report.pdf",
            {"Location": "/download/report.pdf"},
        )
        final = FakeResponse(200, "https://www.ril.com/download/report.pdf", content=payload)
        with patch("research_engine.pdf_extract.requests.get", side_effect=[redirect, final]) as get:
            result = download_public_pdf("https://www.ril.com/report.pdf", {"www.ril.com"})
        self.assertEqual(result["content"], payload)
        self.assertEqual(result["byte_count"], len(payload))
        self.assertTrue(redirect.closed)
        self.assertTrue(final.closed)
        self.assertEqual(get.call_count, 2)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_public_pdf_download_rejects_off_host_redirect_and_non_pdf(self):
        class FakeResponse:
            def __init__(self, status_code, url, headers=None, content=b""):
                self.status_code, self.url = status_code, url
                self.headers, self.content, self.closed = headers or {}, content, False
            def raise_for_status(self):
                return None
            def iter_content(self, chunk_size=65536):
                yield self.content
            def close(self):
                self.closed = True
        redirect = FakeResponse(
            302, "https://www.ril.com/report.pdf",
            {"Location": "https://evil.example/report.pdf"},
        )
        with patch("research_engine.pdf_extract.requests.get", return_value=redirect):
            with self.assertRaises(ValueError):
                download_public_pdf("https://www.ril.com/report.pdf", {"www.ril.com"})
        self.assertTrue(redirect.closed)
        html = FakeResponse(200, "https://www.ril.com/report.pdf", content=b"<html>not pdf</html>")
        with patch("research_engine.pdf_extract.requests.get", return_value=html):
            with self.assertRaises(ValueError):
                download_public_pdf("https://www.ril.com/report.pdf", {"www.ril.com"})
        self.assertTrue(html.closed)

class PdfExtractionTests(unittest.TestCase):
    def test_two_stage_pdf_page_locator_and_table_extractor(self):
        import tempfile
        from pathlib import Path
        from reportlab.pdfgen import canvas

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "annual-report.pdf"
            c = canvas.Canvas(str(path))
            for index in range(1, 7):
                if index == 2:
                    c.drawString(60, 760, "CONSOLIDATED STATEMENT OF PROFIT AND LOSS")
                    c.drawString(60, 720, "Revenue from operations                 1,250.00")
                    c.drawString(60, 700, "Profit after tax                          125.00")
                elif index == 4:
                    c.drawString(60, 760, "CONSOLIDATED BALANCE SHEET")
                    c.drawString(60, 720, "Total assets                             5,000.00")
                    c.drawString(60, 700, "Total equity and liabilities              5,000.00")
                elif index == 5:
                    c.drawString(60, 760, "CONSOLIDATED CASH FLOW STATEMENT")
                    c.drawString(60, 720, "Net cash from operating activities         250.00")
                    c.drawString(60, 700, "Net cash used in investing activities      (75.00)")
                else:
                    c.drawString(60, 760, f"Annual report narrative page {index}")
                c.showPage()
            c.save()

            located = locate_statement_pages(str(path))
            self.assertEqual(located["matches"]["consolidated_profit_and_loss"], [2])
            self.assertEqual(located["matches"]["consolidated_balance_sheet"], [4])
            self.assertEqual(located["matches"]["consolidated_cash_flow"], [5])
            selected = extract_selected_pages(str(path), [2, 4, 5])
            self.assertEqual(selected["count"], 3)
            self.assertIn("CONSOLIDATED STATEMENT OF PROFIT AND LOSS",
                          selected["pages"][0]["text"])
            with self.assertRaises(ValueError):
                extract_selected_pages(str(path), [99])

    def test_pdf_page_locator_handles_empty_or_missing_heading(self):
        import tempfile
        from pathlib import Path
        from reportlab.pdfgen import canvas
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "other.pdf"
            c = canvas.Canvas(str(path))
            c.drawString(60, 760, "General company overview")
            c.showPage()
            c.save()
            result = locate_statement_pages(str(path))
            self.assertEqual(result["matches"]["consolidated_cash_flow"], [])


class LiveSecurityMasterRegressionTests(unittest.TestCase):
    def test_sm_and_st_rows_for_same_isin_form_one_effective_identity(self):
        snapshots = [
            {"exchange": "NSE", "segment": "SME", "symbol": "GGBL",
             "series": "SM", "isin": "INE0R8C01018", "scrip_code": "14747",
             "observed_on": date(2026, 12, 28),
             "effective_from": date(2014, 7, 13),
             "date_basis": "official_exchange_effective_dates"},
            {"exchange": "NSE", "segment": "SME", "symbol": "GGBL",
             "series": "ST", "isin": "INE0R8C01018", "scrip_code": "14748",
             "observed_on": date(2026, 12, 28),
             "effective_from": date(2014, 7, 13),
             "date_basis": "official_exchange_effective_dates"},
        ]
        history = build_effective_security_history(snapshots)
        self.assertEqual(history["date_basis"], "official_exchange_effective_dates")
        self.assertEqual(len(history["records"]), 1)
        self.assertEqual(history["records"][0].isin, "INE0R8C01018")
        self.assertEqual(history["ambiguous_observations"], [])

    def test_watchlist_match_collapses_same_isin_sm_st_variants(self):
        master = [
            {"exchange": "NSE", "symbol": "GGBL", "segment": "SME",
             "series": "SM", "scrip_code": "14747", "isin": "INE0R8C01018"},
            {"exchange": "NSE", "symbol": "GGBL", "segment": "SME",
             "series": "ST", "scrip_code": "14748", "isin": "INE0R8C01018"},
        ]
        result = reconcile_watchlist_security({"CODE": "NSE:SME:GGBL"}, master)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(result["security"]["series_variants"], ["SM", "ST"])
        self.assertEqual(result["security"]["instrument_id_variants"], ["14747", "14748"])

    def test_watchlist_match_keeps_different_isins_ambiguous(self):
        master = [
            {"exchange": "NSE", "symbol": "GGBL", "segment": "SME",
             "series": "SM", "scrip_code": "14747", "isin": "INE0R8C01018"},
            {"exchange": "NSE", "symbol": "GGBL", "segment": "SME",
             "series": "ST", "scrip_code": "14747", "isin": "INE0R8C01019"},
        ]
        result = reconcile_watchlist_security({"CODE": "NSE:SME:GGBL"}, master)
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(result["candidate_count"], 2)




if __name__ == "__main__":
    unittest.main()
