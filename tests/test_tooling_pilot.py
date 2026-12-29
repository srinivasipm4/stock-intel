import importlib.util
import unittest
from datetime import date

# The standard production CI intentionally does not install experimental
# libraries. Dedicated tooling-pilot CI installs the extras and runs this
# module; keep normal CI isolated from those optional dependencies.
for _module in ("pandas", "pydantic", "rapidfuzz", "spacy"):
    if importlib.util.find_spec(_module) is None:
        raise unittest.SkipTest(
            f"Experimental tooling dependency {_module!r} is not installed"
        )
from decimal import Decimal

from pydantic import ValidationError

from tooling_pilot import (
    NewsEvidenceRecord,
    NormalizedFinancialFact,
    build_spacy_alias_matcher,
    calculate_volume_metrics,
    extract_official_article_text,
    fuzzy_company_candidates,
)


class FuzzyCompanyMatchingTests(unittest.TestCase):
    def setUp(self):
        self.aliases = {
            "NSE:TCS": ["Tata Consultancy Services"],
            "NSE:HDFCBANK": ["HDFC Bank"],
            "NSE:RELIANCE": ["Reliance Industries"],
        }

    def test_fuzzy_match_handles_minor_company_name_variation_as_candidate(self):
        result = fuzzy_company_candidates(
            "Tata Consultancy Service wins a large international technology contract",
            self.aliases,
        )
        self.assertEqual([item["stock_code"] for item in result], ["NSE:TCS"])
        self.assertGreaterEqual(result[0]["score"], 92)
        self.assertTrue(result[0]["requires_corroboration"])

    def test_fuzzy_match_rejects_similarly_named_but_different_issuer(self):
        result = fuzzy_company_candidates(
            "HDFC Life launches a new insurance savings product",
            self.aliases,
        )
        self.assertNotIn("NSE:HDFCBANK", [item["stock_code"] for item in result])

    def test_fuzzy_match_ignores_short_generic_aliases(self):
        result = fuzzy_company_candidates(
            "ABC announces a new contract in India",
            {"NSE:ABC": ["ABC", "India"]},
        )
        self.assertEqual(result, [])

    def test_fuzzy_candidates_reject_nearby_issuer_name_collisions(self):
        cases = [
            (
                "Settlement Calendar for Offer for sale of shares of Steel Authority of India Limited",
                {
                    "NSE:SAIL": ["Steel Authority of India"],
                    "NSE:GAIL": ["Gas Authority of India Limited"],
                },
                {"NSE:SAIL"},
            ),
            (
                "Change in symbol of ETF Schemes of Motilal Oswal Asset Management Company Limited",
                {
                    "NSE:MOTILALOFS": ["Motilal Oswal"],
                    "NSE:HDFCAMC": ["HDFC Asset Management Company Limited"],
                },
                {"NSE:MOTILALOFS"},
            ),
            (
                "Listing of further issue of Bharti Airtel Limited",
                {
                    "NSE:BHARTIARTL": ["Bharti Airtel"],
                    "NSE:EPL": ["EPL Limited"],
                },
                {"NSE:BHARTIARTL"},
            ),
        ]
        for article, aliases, expected in cases:
            with self.subTest(article=article):
                result = fuzzy_company_candidates(article, aliases)
                self.assertEqual(
                    {item["stock_code"] for item in result},
                    expected,
                )

    def test_fuzzy_matching_is_not_a_final_issuer_match(self):
        result = fuzzy_company_candidates(
            "Tata Consultancy Service wins a new contract",
            self.aliases,
        )
        self.assertTrue(all(item["requires_corroboration"] for item in result))


class SpacyAliasMatcherTests(unittest.TestCase):
    def test_entity_ruler_finds_issuer_alias_without_large_ner_model(self):
        nlp = build_spacy_alias_matcher({
            "NSE:RELIANCE": ["Reliance Industries", "RIL"],
            "NSE:TCS": ["Tata Consultancy Services"],
        })
        doc = nlp("Reliance Industries announced a new capital investment.")
        hits = [(ent.text, ent.label_, ent.ent_id_) for ent in doc.ents]
        self.assertIn(("Reliance Industries", "ORG", "NSE:RELIANCE"), hits)


class OfficialArticleExtractionTests(unittest.TestCase):
    def test_extraction_rejects_non_official_domains(self):
        with self.assertRaises(ValueError):
            extract_official_article_text(
                "https://example.com/article",
                "<html><body><article>Some text</article></body></html>",
            )

    def test_extraction_rejects_http(self):
        with self.assertRaises(ValueError):
            extract_official_article_text(
                "http://pib.gov.in/article",
                "<html><body><article>Some text</article></body></html>",
            )

    @unittest.skipUnless(importlib.util.find_spec("trafilatura"), "trafilatura is not installed")
    def test_trafilatura_extracts_main_text_from_official_html_fixture(self):
        paragraphs = " ".join(
            "The Reserve Bank of India published an official monetary policy update for regulated entities."
            for _ in range(10)
        )
        html = (
            "<html><head><title>RBI policy notice</title></head>"
            "<body><nav>Navigation</nav><article><h1>Monetary policy update</h1>"
            f"<p>{paragraphs}</p></article><footer>Footer content</footer></body></html>"
        )
        text = extract_official_article_text("https://rbi.org.in/press/123", html)
        self.assertIn("Reserve Bank of India", text)
        self.assertLessEqual(len(text), 20_000)


class PydanticValidationTests(unittest.TestCase):
    def test_news_item_accepts_official_source_provenance(self):
        item = NewsEvidenceRecord.model_validate({
            "title": "RBI issues a new banking notification",
            "source_name": "RBI",
            "source_url": "https://www.rbi.org.in/notifications/123",
            "published_at": "2026-12-29T10:00:00+05:30",
            "matched_stock_code": "NSE:HDFCBANK",
            "match_type": "specific_sector",
            "source_type": "official_government",
        })
        self.assertEqual(item.source_type, "official_government")

    def test_news_item_rejects_http_or_missing_provenance(self):
        with self.assertRaises(ValidationError):
            NewsEvidenceRecord.model_validate({
                "title": "RBI notice",
                "source_name": "RBI",
                "source_url": "http://rbi.org.in/notice/1",
                "match_type": "macro_context",
                "source_type": "official_government",
            })

    def test_instant_financial_fact_requires_instant_date(self):
        fact = NormalizedFinancialFact.model_validate({
            "issuer_id": "L12345",
            "issuer_scheme": "https://example.test/CIN",
            "concept_qname": "ind-as:RevenueFromOperations",
            "value": "123450000",
            "period_type": "instant",
            "instant_date": "2026-12-31",
            "unit_measures": ["iso4217:INR"],
            "currency": "INR",
            "consolidation_basis": "consolidated",
            "validation_status": "validated",
        })
        self.assertEqual(fact.value, Decimal("123450000"))

    def test_duration_financial_fact_requires_both_dates_and_order(self):
        valid = {
            "issuer_id": "L12345",
            "issuer_scheme": "https://example.test/CIN",
            "concept_qname": "ind-as:RevenueFromOperations",
            "value": "1000",
            "period_type": "duration",
            "period_start": "2026-10-01",
            "period_end": "2026-12-31",
            "unit_measures": ["iso4217:INR"],
            "consolidation_basis": "standalone",
        }
        fact = NormalizedFinancialFact.model_validate(valid)
        self.assertEqual(fact.period_start, date(2026, 10, 1))
        with self.assertRaises(ValidationError):
            NormalizedFinancialFact.model_validate({
                **valid,
                "period_start": "2027-01-01",
                "period_end": "2026-12-31",
            })

    def test_unidentified_basis_cannot_be_marked_validated(self):
        with self.assertRaises(ValidationError):
            NormalizedFinancialFact.model_validate({
                "issuer_id": "L12345",
                "issuer_scheme": "https://example.test/CIN",
                "concept_qname": "ind-as:RevenueFromOperations",
                "value": "1000",
                "period_type": "instant",
                "instant_date": "2026-12-31",
                "unit_measures": ["iso4217:INR"],
                "validation_status": "validated",
            })


class PandasVolumeCalculationTests(unittest.TestCase):
    def test_latest_volume_compares_with_prior_session_and_previous_20_average(self):
        volumes = list(range(10, 201, 10)) + [240]
        result = calculate_volume_metrics(volumes, average_window=20)
        self.assertTrue(result["available"])
        self.assertEqual(result["latest_volume"], 240)
        self.assertEqual(result["previous_session_volume"], 200)
        self.assertEqual(result["average_previous_sessions"], 105)
        self.assertAlmostEqual(result["change_vs_previous_session_pct"], 20.0)
        self.assertAlmostEqual(result["change_vs_average_pct"], (240 - 105) / 105 * 100)

    def test_insufficient_volume_history_is_not_reported_as_zero(self):
        result = calculate_volume_metrics([100, 200, 300], average_window=20)
        self.assertFalse(result["available"])
        self.assertIsNone(result["change_vs_average_pct"])


if __name__ == "__main__":
    unittest.main()
