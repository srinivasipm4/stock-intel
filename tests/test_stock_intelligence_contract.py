import math
import unittest

from stock_intelligence_contract import (
    DuplicateStockCodeError,
    FormulaOwnedCellError,
    StockCodeNotFoundError,
    StockIntelligenceContractError,
    build_stock_intelligence_score_patch,
    calculate_overall_score,
)


class OverallScoreContractTests(unittest.TestCase):
    def test_two_available_components_are_insufficient(self):
        self.assertEqual(
            calculate_overall_score({
                "Technical_Score": 80,
                "News_Sentiment_Score": 60,
            }),
            "Insufficient Data",
        )

    def test_four_components_and_eighty_percent_weight_are_eligible(self):
        scores = {
            "Fundamental_Score": 80,
            "Growth_Score": 70,
            "Technical_Score": 60,
            "News_Sentiment_Score": 50,
        }
        expected = (80 * 20 + 70 * 30 + 60 * 15 + 50 * 15) / 80
        self.assertAlmostEqual(calculate_overall_score(scores), expected)

    def test_four_components_but_only_fifty_five_percent_weight_are_insufficient(self):
        self.assertEqual(
            calculate_overall_score({
                "Fundamental_Score": 80,
                "Valuation_Score": 70,
                "Technical_Score": 60,
                "Sector_Strength_Score": 50,
            }),
            "Insufficient Data",
        )

    def test_three_components_are_insufficient_even_when_weight_coverage_is_high(self):
        self.assertEqual(
            calculate_overall_score({
                "Fundamental_Score": 80,
                "Growth_Score": 70,
                "News_Sentiment_Score": 60,
            }),
            "Insufficient Data",
        )

    def test_missing_values_are_not_treated_as_zero(self):
        score = calculate_overall_score({
            "Fundamental_Score": 100,
            "Growth_Score": 100,
            "Valuation_Score": None,
            "Technical_Score": 100,
            "News_Sentiment_Score": 100,
            "Sector_Strength_Score": "",
        })
        self.assertEqual(score, 100.0)

    def test_zero_is_a_valid_numeric_score(self):
        score = calculate_overall_score({
            "Fundamental_Score": 0,
            "Growth_Score": 100,
            "Valuation_Score": 50,
            "Technical_Score": 50,
        })
        self.assertAlmostEqual(score, (0 * 20 + 100 * 30 + 50 * 10 + 50 * 15) / 75)

    def test_invalid_component_types_and_ranges_are_rejected(self):
        for invalid in (True, "75", float("nan"), float("inf"), -0.01, 100.01):
            with self.subTest(invalid=invalid):
                with self.assertRaises(StockIntelligenceContractError):
                    calculate_overall_score({
                        "Fundamental_Score": invalid,
                        "Growth_Score": 70,
                        "Technical_Score": 60,
                        "News_Sentiment_Score": 50,
                    })

    def test_unknown_component_is_rejected(self):
        with self.assertRaises(StockIntelligenceContractError):
            calculate_overall_score({"Momentum_Score": 70})


class ScorePatchContractTests(unittest.TestCase):
    def setUp(self):
        self.existing_rows = [{
            "_row_number": 2,
            "Stock_Code": "NSE:ABC",
            "Fundamental_Score": "",
            "Growth_Score": "",
            "Valuation_Score": "",
            "Sector_Strength_Score": "",
            "_formulas": {},
        }]

    def test_patch_contains_only_four_blank_score_inputs(self):
        patch = build_stock_intelligence_score_patch(
            " nse:abc ",
            {
                "Fundamental_Score": 70,
                "Growth_Score": 80,
                "Valuation_Score": 60,
                "Sector_Strength_Score": 90,
            },
            self.existing_rows,
        )
        self.assertEqual(patch.stock_code, "NSE:ABC")
        self.assertEqual(patch.row_number, 2)
        self.assertEqual(
            dict(patch.updates),
            {
                "Fundamental_Score": 70.0,
                "Growth_Score": 80.0,
                "Valuation_Score": 60.0,
                "Sector_Strength_Score": 90.0,
            },
        )
        self.assertEqual(patch.skipped_existing, ())
        self.assertEqual(patch.missing_inputs, ())

    def test_existing_score_is_never_overwritten(self):
        rows = [dict(self.existing_rows[0], Growth_Score=55)]
        patch = build_stock_intelligence_score_patch(
            "NSE:ABC",
            {"Fundamental_Score": 70, "Growth_Score": 90},
            rows,
        )
        self.assertEqual(dict(patch.updates), {"Fundamental_Score": 70.0})
        self.assertEqual(patch.skipped_existing, ("Growth_Score",))

    def test_missing_model_fields_are_omitted_not_zeroed_or_cleared(self):
        patch = build_stock_intelligence_score_patch(
            "NSE:ABC",
            {"Fundamental_Score": 0, "Growth_Score": None},
            self.existing_rows,
        )
        self.assertEqual(dict(patch.updates), {"Fundamental_Score": 0.0})
        self.assertIn("Growth_Score", patch.missing_inputs)
        self.assertNotIn("Growth_Score", patch.updates)

    def test_unknown_score_field_is_rejected(self):
        with self.assertRaises(StockIntelligenceContractError):
            build_stock_intelligence_score_patch(
                "NSE:ABC", {"Overall_Score": 75}, self.existing_rows
            )

    def test_invalid_score_is_rejected(self):
        with self.assertRaises(StockIntelligenceContractError):
            build_stock_intelligence_score_patch(
                "NSE:ABC", {"Fundamental_Score": True}, self.existing_rows
            )

    def test_formula_in_candidate_input_cell_is_never_overwritten(self):
        rows = [dict(
            self.existing_rows[0],
            _formulas={"Fundamental_Score": "=1+1"},
        )]
        with self.assertRaises(FormulaOwnedCellError):
            build_stock_intelligence_score_patch(
                "NSE:ABC", {"Fundamental_Score": 70}, rows
            )

    def test_missing_stock_code_fails_closed_without_append(self):
        with self.assertRaises(StockCodeNotFoundError):
            build_stock_intelligence_score_patch(
                "NSE:MISSING", {"Fundamental_Score": 70}, self.existing_rows
            )

    def test_duplicate_stock_code_fails_closed(self):
        rows = self.existing_rows + [dict(self.existing_rows[0], _row_number=3)]
        with self.assertRaises(DuplicateStockCodeError):
            build_stock_intelligence_score_patch(
                "NSE:ABC", {"Fundamental_Score": 70}, rows
            )

    def test_blank_stock_code_is_rejected(self):
        with self.assertRaises(StockIntelligenceContractError):
            build_stock_intelligence_score_patch(
                "", {"Fundamental_Score": 70}, self.existing_rows
            )


if __name__ == "__main__":
    unittest.main()
