import copy
import json
import unittest
from decimal import Decimal
from pathlib import Path

from hdfcbank_banking_reconciliation import reconcile_hdfcbank_facts


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "hdfcbank_q2fy27_consolidated_facts.json"
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _facts():
    return copy.deepcopy(FIXTURE["facts"])


class HdfcBankingReconciliationTests(unittest.TestCase):
    def test_source_fixture_contains_actual_verified_facts(self):
        self.assertEqual(FIXTURE["source"]["sha256"], "41840bebf50eacb915fe9ddd2d7cd2bace3d6fffdaa0898a482bd56ddd94aa3b")
        self.assertEqual(FIXTURE["source"]["scrip_code"], "500180")
        self.assertEqual(FIXTURE["source"]["basis"], "Consolidated")
        self.assertEqual(len(FIXTURE["facts"]), 49)

    def test_all_bank_specific_equations_pass_on_actual_hdfc_filing_facts(self):
        report = reconcile_hdfcbank_facts({"facts": _facts()})
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["check_count"], 15)
        self.assertEqual(report["passed_count"], 15)
        self.assertEqual(report["failed_count"], 0)
        self.assertEqual(report["incomplete_count"], 0)
        self.assertEqual(report["provider_api_calls"], 0)

    def test_material_profit_before_tax_mismatch_fails(self):
        facts = _facts()
        target = next(f for f in facts if f["concept"] == "profitlossfromordinaryactivitiesbeforetax" and f["period"] == {"startdate": "2026-07-01", "enddate": "2026-09-30"})
        target["normalized_value"] = str(int(target["normalized_value"]) + 100000000)
        report = reconcile_hdfcbank_facts({"facts": facts})
        failed = [c for c in report["checks"] if c["name"] == "profit_before_tax_reconciles_to_income_less_expenses_and_provisions" and c["period"] == "Q2 FY2026-27"]
        self.assertEqual(failed[0]["status"], "failed")
        self.assertEqual(report["status"], "failed")

    def test_missing_fact_is_incomplete_not_zero_filled(self):
        facts = _facts()
        facts = [f for f in facts if not (f["concept"] == "interestearned" and f["period"] == {"startdate": "2026-07-01", "enddate": "2026-09-30"})]
        report = reconcile_hdfcbank_facts({"facts": facts})
        self.assertEqual(report["status"], "incomplete")
        check = next(c for c in report["checks"] if c["name"] == "interest_earned_equals_bank_interest_components" and c["period"] == "Q2 FY2026-27")
        self.assertEqual(check["status"], "incomplete")
        self.assertIn("missing_fact", {issue["code"] for issue in check["issues"]})

    def test_duplicate_fact_fails_closed(self):
        facts = _facts()
        original = next(f for f in facts if f["concept"] == "income" and f["period"] == {"startdate": "2026-07-01", "enddate": "2026-09-30"})
        facts.append(copy.deepcopy(original))
        report = reconcile_hdfcbank_facts({"facts": facts})
        check = next(c for c in report["checks"] if c["name"] == "total_income_equals_interest_earned_plus_other_income" and c["period"] == "Q2 FY2026-27")
        self.assertEqual(check["status"], "incomplete")
        self.assertIn("duplicate_fact", {issue["code"] for issue in check["issues"]})

    def test_wrong_currency_unit_is_incomplete(self):
        facts = _facts()
        target = next(f for f in facts if f["concept"] == "deposits")
        target["unit"] = ["xbrli:pure"]
        report = reconcile_hdfcbank_facts({"facts": facts})
        check = next(c for c in report["checks"] if c["name"] == "capital_and_liabilities_reconcile_to_bank_funding_components")
        self.assertEqual(check["status"], "incomplete")
        self.assertIn("unit_mismatch", {issue["code"] for issue in check["issues"]})

    def test_dimensioned_fact_is_not_used_as_a_dimensionless_total(self):
        facts = _facts()
        target = next(f for f in facts if f["concept"] == "advances")
        target["is_dimensioned"] = True
        target["dimensions"] = [{"dimension": "test:Axis", "member": "test:Member", "kind": "explicit"}]
        report = reconcile_hdfcbank_facts({"facts": facts})
        check = next(c for c in report["checks"] if c["name"] == "total_assets_reconcile_to_bank_asset_components")
        self.assertEqual(check["status"], "incomplete")
        self.assertIn("missing_fact", {issue["code"] for issue in check["issues"]})

    def test_wrong_entity_identifier_is_rejected(self):
        facts = _facts()
        next(f for f in facts if f["concept"] == "deposits")["entity"] = "500325"
        report = reconcile_hdfcbank_facts({"facts": facts})
        check = next(c for c in report["checks"] if c["name"] == "capital_and_liabilities_reconcile_to_bank_funding_components")
        self.assertEqual(check["status"], "incomplete")
        self.assertIn("issuer_mismatch", {issue["code"] for issue in check["issues"]})

    def test_xbrl_decimal_rounding_tolerance_is_applied(self):
        facts = _facts()
        target = next(f for f in facts if f["concept"] == "interestearned" and f["period"] == {"startdate": "2026-07-01", "enddate": "2026-09-30"})
        target["normalized_value"] = str(int(target["normalized_value"]) + 50000)
        report = reconcile_hdfcbank_facts({"facts": facts})
        check = next(c for c in report["checks"] if c["name"] == "total_income_equals_interest_earned_plus_other_income" and c["period"] == "Q2 FY2026-27")
        self.assertEqual(check["status"], "passed")
        self.assertGreater(Decimal(check["rounding_tolerance_inr"]), Decimal("0"))

    def test_difference_beyond_xbrl_rounding_tolerance_fails(self):
        facts = _facts()
        target = next(f for f in facts if f["concept"] == "interestearned" and f["period"] == {"startdate": "2026-07-01", "enddate": "2026-09-30"})
        target["normalized_value"] = str(int(target["normalized_value"]) + 1000000)
        report = reconcile_hdfcbank_facts({"facts": facts})
        check = next(c for c in report["checks"] if c["name"] == "total_income_equals_interest_earned_plus_other_income" and c["period"] == "Q2 FY2026-27")
        self.assertEqual(check["status"], "failed")

    def test_zero_valued_npa_and_capital_ratio_facts_are_not_presented_as_valid_metrics(self):
        report = reconcile_hdfcbank_facts({"facts": _facts() + [
            {
                "concept": "cet1ratio", "normalized_value": "0",
                "period": {"startdate": "2026-07-01", "enddate": "2026-09-30"},
                "unit": ["xbrli:pure"], "dimensions": [], "is_dimensioned": False,
            },
            {
                "concept": "grossnonperformingassets", "normalized_value": "0",
                "period": {"startdate": "2026-07-01", "enddate": "2026-09-30"},
                "unit": ["iso4217:INR"], "dimensions": [], "is_dimensioned": False,
            },
        ]})
        excluded = report["zero_valued_indicators_excluded_from_analysis"]
        self.assertEqual({x["concept"] for x in excluded}, {"cet1ratio", "grossnonperformingassets"})
        self.assertTrue(all(x["interpretation"] == "reported_zero_not_used_as_a_validated_ratio_or_quality_metric" for x in excluded))

    def test_empty_input_is_incomplete(self):
        self.assertEqual(reconcile_hdfcbank_facts({"facts": []})["status"], "incomplete")
        self.assertEqual(reconcile_hdfcbank_facts({})["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
