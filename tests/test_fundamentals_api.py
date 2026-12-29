import importlib.util
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

MODULE_PATH = Path(__file__).resolve().parents[1] / "fundamentals-api-test.py"
SPEC = importlib.util.spec_from_file_location("fundamentals_api_test", MODULE_PATH)
api_test = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(api_test)


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.closed = False

    def json(self):
        return self._payload

    def close(self):
        self.closed = True


def dalalos_payload(symbol="ADANIPORTS", basis="consolidated"):
    return {
        "status": "success",
        "data": {
            "name": "Adani Ports and Special Economic Zone Limited",
            "nse_symbol": symbol,
            "isin": "INE742F01042",
            "bse_code": "532921",
            "statement_type": basis,
            "period_type": "quarterly",
            "currency": "INR",
            "periods": [{
                "period_end": "2026-09-30",
                "source": "bse-xbrl",
                "income": {"revenue_from_operations": 1000},
                "balance_sheet": {"total_assets": 5000},
                "cash_flow_available": True,
            }],
        },
        "cached_at": "2026-12-28T12:00:00Z",
        "stale": False,
    }


def fincrux_payload(symbol="ADANIPORTS", basis="consolidated"):
    return {
        "success": "true",
        "company": "ADANI PORTS AND SPECIAL ECONOMIC ZONE LTD",
        "trading_symbol": symbol,
        "data": {
            "statement_type": basis,
            "last_updated_at": "2026-12-28T12:00:00",
            "quarterly_results": [{"period_end": "2026-09-30"}],
            "profit_and_loss": [{"period_end": "2026-09-30"}],
            "balance_sheet": [{"period_end": "2026-09-30"}],
            "cash_flows": [{"period_end": "2026-09-30"}],
            "ratios": [{"period_end": "2026-09-30"}],
            "shareholding_quarterly": [{"period_end": "2026-09-30"}],
            "shareholding_yearly": [{"period_end": "2026-03-31"}],
        },
    }


class FundamentalsApiValidationTests(unittest.TestCase):
    def test_dalalos_identity_basis_and_quarterly_period_validation(self):
        result = api_test.validate_dalalos_payload(dalalos_payload(), "ADANIPORTS")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["period_ends"], ["2026-09-30"])
        self.assertEqual(result["served_basis"], "consolidated")

    def test_dalalos_rejects_wrong_symbol_and_statement_basis(self):
        result = api_test.validate_dalalos_payload(
            dalalos_payload(symbol="OTHER", basis="standalone"), "ADANIPORTS"
        )
        self.assertEqual(result["status"], "VALIDATION_FAILED")
        self.assertFalse(result["identity_ok"])
        self.assertFalse(result["basis_ok"])

    def test_dalalos_rejects_non_quarterly_period_type(self):
        payload = dalalos_payload()
        payload["data"]["period_type"] = "annual"
        result = api_test.validate_dalalos_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "VALIDATION_FAILED")
        self.assertFalse(result["period_type_ok"])

    def test_dalalos_parses_string_stale_flags_without_truthiness_errors(self):
        payload = dalalos_payload()
        payload["stale"] = "false"
        result = api_test.validate_dalalos_payload(payload, "ADANIPORTS")
        self.assertFalse(result["stale"])
        self.assertEqual(result["cache_freshness_status"], "FRESH")

    def test_fincrux_validates_documented_sections_and_accepts_documented_typo(self):
        result = api_test.validate_fincrux_payload(fincrux_payload(), "ADANIPORTS")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["section_counts"]["profit_and_loss"], 1)
        payload = fincrux_payload()
        payload["data"]["quaterly_results"] = payload["data"].pop("quarterly_results")
        typo_result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(typo_result["status"], "PASS")
        self.assertEqual(typo_result["quarterly_section_key"], "quaterly_results")

    def test_fincrux_extracts_provider_specific_period_fields(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            {"financial_year": "FY2026", "quarter_end_date": "2026-09-30", "total_revenue": 100}
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["section_periods"]["quarterly_results"], ["2026-09-30"])
        self.assertNotIn("FY2026", result["section_periods"]["quarterly_results"])
        self.assertIn("quarter_end_date", result["section_period_fields"]["quarterly_results"])
        self.assertNotIn("financial_year", result["section_period_fields"]["quarterly_results"])
        self.assertIn("total_revenue", result["section_row_fields"]["quarterly_results"])

    def test_shape_metadata_reports_nested_structure_without_scalar_values(self):
        shape = api_test._shape_metadata([{"period": "2026-09-30", "financials": {"revenue": 123}}])
        self.assertEqual(shape["root_type"], "array")
        self.assertIn("financials", shape["object_keys"])
        self.assertIn("array[].financials.revenue", shape["paths_sampled"])
        self.assertNotIn("123", str(shape))


    def test_fincrux_recursively_extracts_nested_array_financial_periods(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            {"financials": [
                {"period": "2026-09-30", "revenue": 1234},
                {"period": "2026-06-30", "revenue": 1100},
            ]}
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(
            result["section_periods"]["quarterly_results"],
            ["2026-09-30", "2026-06-30"],
        )
        self.assertEqual(result["quarterly_results_period_count"], 2)
        self.assertIn("financials", result["section_row_fields"]["quarterly_results"])
        self.assertIn("period", result["section_period_fields"]["quarterly_results"])

    def test_fincrux_normalises_timestamp_and_written_date_periods(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            {"period_end": "2026-09-30T00:00:00Z", "financials": {"revenue": 1234}},
            {"period_end": "30 Sep 2026", "financials": {"revenue": 1234}},
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["section_periods"]["quarterly_results"], ["2026-09-30"])

    def test_fincrux_normalises_quarter_labels_in_nested_financial_records(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            {"period": "Q2 FY2026", "financials": {"revenue": 1234}}
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["section_periods"]["quarterly_results"], ["2025-09-30"])

    def test_fincrux_maps_indian_fiscal_quarter_to_calendar_period_end(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            {"period": "Q2 FY27", "financials": {"revenue": 1234}}
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["section_periods"]["quarterly_results"], ["2026-09-30"])

    def test_fincrux_quarterly_results_requires_a_real_quarter_end(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            {"period_end": "2026-09-29", "revenue": 1234}
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "VALIDATION_FAILED")
        self.assertFalse(result["has_quarterly_periods"])
        self.assertEqual(result["invalid_quarterly_period_count"], 1)

    def test_dalalos_quarterly_validator_rejects_non_quarter_end_dates(self):
        payload = dalalos_payload()
        payload["data"]["periods"][0]["period_end"] = "2026-09-29"
        result = api_test.validate_dalalos_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "VALIDATION_FAILED")
        self.assertFalse(result["periods_ok"])
        self.assertEqual(result["invalid_quarter_end_count"], 1)

    def test_all_indian_fiscal_quarters_normalize_to_valid_calendar_quarter_ends(self):
        expected = {
            "Q1 FY27": "2026-06-30",
            "Q2 FY27": "2026-09-30",
            "Q3 FY27": "2026-12-31",
            "Q4 FY27": "2027-03-31",
            "Q1 FY2026": "2025-06-30",
        }
        for label, period_end in expected.items():
            with self.subTest(label=label):
                self.assertEqual(api_test._normalise_period(label), period_end)

    def test_run_aligns_fincrux_indian_fiscal_quarter_with_dalalos_period_end(self):
        dalal = dalalos_payload()
        fincrux = fincrux_payload()
        fincrux["data"]["quarterly_results"] = [
            {"period": "Q2 FY27", "financials": {"sales": 330601}}
        ]
        responses = [FakeResponse(payload=dalal), FakeResponse(payload=fincrux)]
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "DALAL_API_KEY": "test-dalal-key",
            "FINCRUX_API_KEY": "test-fincrux-key",
            "PROVIDER_LEDGER_PATH": str(Path(temp) / "quota.sqlite3"),
        }, clear=False), patch.object(api_test.requests, "get", side_effect=responses):
            report = api_test.run("ADANIPORTS", "consolidated")
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["period_alignment"]["overlap"], ["2026-09-30"])

    def test_fincrux_fails_nonempty_arrays_with_zero_reporting_periods(self):
        payload = fincrux_payload()
        for key in ("quarterly_results", "profit_and_loss", "balance_sheet", "cash_flows"):
            payload["data"][key] = [{"financials": {"revenue": 1234}}]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "VALIDATION_FAILED")
        self.assertTrue(result["has_financial_rows"])
        self.assertFalse(result["has_reporting_periods"])
        self.assertFalse(result["has_quarterly_periods"])
        self.assertEqual(result["reporting_period_count"], 0)
        self.assertEqual(result["quarterly_results_period_count"], 0)

    def test_dalalos_reports_staleness_and_cache_age_separately(self):
        payload = dalalos_payload()
        payload["as_of"] = "2026-09-30"
        payload["cached_at"] = "2026-12-29T00:00:00Z"
        payload["data_age_seconds"] = 3600
        payload["freshness"] = {
            "stale": True,
            "reason_text": "A newer filing is due but not yet available.",
            "reason_codes": ["newer_filing_due"],
            "period": {
                "as_of": "2026-09-30",
                "label": "Q2 FY27",
                "filed_at": "2026-10-30T21:32:55+05:30",
            },
            "source_check": {"status": "recent"},
            "newer_filing": {"period_end": "2026-12-31"},
        }
        result = api_test.validate_dalalos_payload(payload, "ADANIPORTS")
        self.assertEqual(result["freshness_status"], "STALE")
        self.assertEqual(result["data_age_seconds"], 3600)
        self.assertEqual(result["as_of"], "2026-09-30")
        self.assertEqual(
            result["freshness_reason"],
            "A newer filing is due but not yet available.",
        )
        self.assertEqual(result["freshness_reason_codes"], ["newer_filing_due"])
        self.assertEqual(result["freshness_period_label"], "Q2 FY27")
        self.assertEqual(result["freshness_filed_at"], "2026-10-30T21:32:55+05:30")
        self.assertEqual(result["source_check_status"], "recent")
        self.assertTrue(result["newer_filing_present"])

    def test_fincrux_rejects_empty_financial_sections(self):
        payload = fincrux_payload()
        for key in ("quarterly_results", "profit_and_loss", "balance_sheet", "cash_flows"):
            payload["data"][key] = []
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "VALIDATION_FAILED")
        self.assertFalse(result["has_financial_rows"])

    def test_run_makes_one_request_per_provider_and_aligns_periods(self):
        responses = [
            FakeResponse(payload=dalalos_payload()),
            FakeResponse(payload=fincrux_payload()),
        ]
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "DALAL_API_KEY": "test-dalal-key",
            "FINCRUX_API_KEY": "test-fincrux-key",
            "PROVIDER_LEDGER_PATH": str(Path(temp) / "quota.sqlite3"),
        }, clear=False), patch.object(api_test.requests, "get", side_effect=responses) as get:
            report = api_test.run("ADANIPORTS", "consolidated")
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(get.call_count, 2)
        self.assertIn("/stocks/ADANIPORTS/financials", get.call_args_list[0].args[0])
        self.assertEqual(get.call_args_list[0].kwargs["headers"]["Authorization"], "Bearer test-dalal-key")
        self.assertIn("/api/financials/ADANIPORTS", get.call_args_list[1].args[0])
        self.assertEqual(get.call_args_list[1].kwargs["params"]["api_key"], "test-fincrux-key")
        self.assertEqual(report["period_alignment"]["overlap"], ["2026-09-30"])
        self.assertTrue(all(response.closed for response in responses))

    def test_period_alignment_excludes_annual_shareholding_dates(self):
        dalal = dalalos_payload()
        dalal["data"]["periods"] = [{"period_end": "2026-03-31"}]
        fincrux = fincrux_payload()
        fincrux["data"]["quarterly_results"] = [{"period_end": "2026-09-30"}]
        # These sections may be annual in Fincrux's response. They must
        # not create a false quarterly overlap with DalalOS.
        fincrux["data"]["profit_and_loss"] = [{"period_end": "2026-03-31"}]
        fincrux["data"]["balance_sheet"] = [{"period_end": "2026-03-31"}]
        fincrux["data"]["cash_flows"] = [{"period_end": "2026-03-31"}]
        fincrux["data"]["ratios"] = [{"period_end": "2026-03-31"}]
        fincrux["data"]["shareholding_quarterly"] = [{"period_end": "2026-09-30"}]
        fincrux["data"]["shareholding_yearly"] = [{"period_end": "2026-03-31"}]
        responses = [
            FakeResponse(payload=dalal),
            FakeResponse(payload=fincrux),
        ]
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "DALAL_API_KEY": "test-dalal-key",
            "FINCRUX_API_KEY": "test-fincrux-key",
            "PROVIDER_LEDGER_PATH": str(Path(temp) / "quota.sqlite3"),
        }, clear=False), patch.object(api_test.requests, "get", side_effect=responses):
            report = api_test.run("ADANIPORTS", "consolidated")
        alignment = report["period_alignment"]
        self.assertEqual(alignment["period_basis"], "quarterly_results_and_quarterly_shareholding_only")
        self.assertEqual(alignment["overlap"], [])
        self.assertEqual(alignment["dalalos_only"], ["2026-03-31"])
        self.assertEqual(alignment["fincrux_only"], ["2026-09-30"])
        self.assertEqual(alignment["fincrux_annual_shareholding_periods"], ["2026-03-31"])
        self.assertEqual(alignment["fincrux_other_section_periods"]["profit_and_loss"], ["2026-03-31"])
        self.assertEqual(alignment["fincrux_other_section_periods"]["cash_flows"], ["2026-03-31"])


    def test_run_reuses_successful_cached_responses_without_new_requests(self):
        responses = [
            FakeResponse(payload=dalalos_payload()),
            FakeResponse(payload=fincrux_payload()),
        ]
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "DALAL_API_KEY": "test-dalal-key",
            "FINCRUX_API_KEY": "test-fincrux-key",
            "PROVIDER_LEDGER_PATH": str(Path(temp) / "quota.sqlite3"),
        }, clear=False):
            with patch.object(api_test.requests, "get", side_effect=responses) as first_get:
                first = api_test.run("ADANIPORTS", "consolidated")
            self.assertEqual(first["status"], "PASS")
            self.assertEqual(first_get.call_count, 2)
            with patch.object(api_test.requests, "get") as second_get:
                second = api_test.run("ADANIPORTS", "consolidated")
            self.assertEqual(second["status"], "PASS")
            self.assertEqual(second_get.call_count, 0)
            self.assertTrue(second["providers"]["dalalos"]["cache_hit"])
            self.assertTrue(second["providers"]["fincrux"]["cache_hit"])

    def test_governed_request_opens_breaker_after_429_and_does_not_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            ledger = api_test.ProviderQuotaLedger(Path(temp) / "quota.sqlite3")
            response = FakeResponse(status_code=429)
            with patch.object(api_test.requests, "get", return_value=response) as get:
                first = api_test._governed_request(
                    ledger, "fincrux", "https://api.fincrux.org/api/financials/ABC",
                    endpoint="/api/financials/ABC", cache_params={"basis": "consolidated"},
                )
                second = api_test._governed_request(
                    ledger, "fincrux", "https://api.fincrux.org/api/financials/ABC",
                    endpoint="/api/financials/ABC", cache_params={"basis": "consolidated"},
                )
            self.assertEqual(first[0], 429)
            self.assertEqual(first[2]["error_category"], "RATE_LIMITED_NO_RETRY")
            self.assertEqual(second[2]["status"], "SKIPPED_CIRCUIT_OPEN")
            self.assertEqual(get.call_count, 1)
            self.assertTrue(response.closed)

    def test_http_429_is_recorded_without_retry(self):
        response = FakeResponse(status_code=429)
        with patch.object(api_test.requests, "get", return_value=response) as get:
            status, payload, error = api_test._request_json("Fincrux", "https://api.fincrux.org/api/financials/ADANIPORTS")
        self.assertEqual(status, 429)
        self.assertIsNone(payload)
        self.assertEqual(error["error_category"], "RATE_LIMITED_NO_RETRY")
        self.assertFalse(error["retry_performed"])
        self.assertEqual(get.call_count, 1)
        self.assertTrue(response.closed)

    def test_missing_secrets_skip_providers_without_network_calls(self):
        with patch.dict(os.environ, {"DALAL_API_KEY": "", "FINCRUX_API_KEY": ""}, clear=False), \
             patch.object(api_test.requests, "get") as get:
            report = api_test.run("ADANIPORTS", "consolidated")
        self.assertEqual(report["status"], "PARTIAL_OR_FAILED")
        self.assertEqual(report["providers"]["dalalos"]["status"], "SKIPPED_MISSING_SECRET")
        self.assertEqual(report["providers"]["fincrux"]["status"], "SKIPPED_MISSING_SECRET")
        get.assert_not_called()


    def test_fincrux_extracts_row_major_matrix_header_periods_and_metric_values(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            ["Category", "Dec 2024", "Mar 2025", "Jun 2025", "Sep 2025",
             "Dec 2025", "Mar 2026", "Jun 2026", "Sep 2026"],
            ["Sales", 239986, 261388, 243632, 254623, 264905, 294059, 309468, 330601],
            ["Expenses", 196197, 217556, 200727, 208738, 218887, 249918, 261951, 273985],
            ["Net Profit", 21930, 22611, 30783, 22092, 22290, 20589, 23196, 29550],
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(
            result["section_periods"]["quarterly_results"],
            ["2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30",
             "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"],
        )
        self.assertIn(
            "row_major_header_columns",
            result["section_matrix_layouts"]["quarterly_results"],
        )
        records = result["section_matrix_metric_records"]["quarterly_results"]
        sales_sep_2026 = next(
            row for row in records
            if row["metric"] == "Sales" and row["period"] == "2026-09-30"
        )
        self.assertEqual(sales_sep_2026["value"], 330601.0)

    def test_fincrux_extracts_headers_rows_object_matrix(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = {
            "headers": ["Particulars", "Jun 2026", "Sep 2026"],
            "rows": [
                ["Sales", "309,468", "330,601"],
                ["Net Profit", "23,196", "29,550"],
            ],
        }
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(
            result["section_periods"]["quarterly_results"],
            ["2026-06-30", "2026-09-30"],
        )
        records = result["section_matrix_metric_records"]["quarterly_results"]
        self.assertTrue(any(
            row["metric"] == "Sales" and row["period"] == "2026-09-30"
            and row["value"] == 330601.0 for row in records
        ))

    def test_fincrux_extracts_date_first_transposed_matrix(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            ["Period", "Sales", "Expenses", "Net Profit"],
            ["Jun 2026", 309468, 261951, 23196],
            ["Sep 2026", 330601, 273985, 29550],
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(
            result["section_periods"]["quarterly_results"],
            ["2026-06-30", "2026-09-30"],
        )
        records = result["section_matrix_metric_records"]["quarterly_results"]
        self.assertTrue(any(
            row["metric"] == "Sales" and row["period"] == "2026-09-30"
            and row["value"] == 330601.0 for row in records
        ))

    def test_fincrux_separates_schema_success_from_financial_data_failure(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            ["Category", "Metric A", "Metric B"],
            ["Sales", 100, 110],
        ]
        for key in ("profit_and_loss", "balance_sheet", "cash_flows"):
            payload["data"][key] = [{"financials": {"value": 100}}]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["schema_status"], "PASS")
        self.assertEqual(result["financial_data_status"], "FINANCIAL_DATA_FAILED")
        self.assertEqual(result["status"], "VALIDATION_FAILED")
        self.assertEqual(result["quarterly_results_period_count"], 0)

    def test_fincrux_rejects_malformed_matrix_container(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = {
            "headers": "Sep 2026",
            "rows": [["Sales", 330601]],
        }
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["schema_status"], "SCHEMA_FAILED")
        self.assertIn("quarterly_results", result["missing_or_invalid_sections"])

    def test_fincrux_month_headers_normalize_to_calendar_period_ends(self):
        self.assertEqual(api_test._normalise_period("Mar 2026"), "2026-03-31")
        self.assertEqual(api_test._normalise_period("Feb 2024"), "2024-02-29")
        self.assertEqual(api_test._normalise_period("Sep 2026"), "2026-09-30")

    def test_fincrux_annual_sections_do_not_create_quarterly_alignment(self):
        dalal = dalalos_payload()
        fincrux = fincrux_payload()
        fincrux["data"]["quarterly_results"] = [
            ["Category", "Mar 2026", "Jun 2026", "Sep 2026"],
            ["Sales", 294059, 309468, 330601],
        ]
        fincrux["data"]["shareholding_yearly"] = [{"financial_year": "FY2026"}]
        responses = [FakeResponse(payload=dalal), FakeResponse(payload=fincrux)]
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "DALAL_API_KEY": "test-dalal-key",
            "FINCRUX_API_KEY": "test-fincrux-key",
            "PROVIDER_LEDGER_PATH": str(Path(temp) / "quota.sqlite3"),
        }, clear=False), patch.object(api_test.requests, "get", side_effect=responses):
            report = api_test.run("ADANIPORTS", "consolidated")
        self.assertEqual(report["period_alignment"]["overlap"], ["2026-09-30"])
        self.assertEqual(report["period_alignment"]["fincrux_annual_shareholding_periods"], ["FY2026"])

    def test_fincrux_last_updated_naive_timestamp_is_not_given_assumed_timezone(self):
        result = api_test.validate_fincrux_payload(fincrux_payload(), "ADANIPORTS")
        self.assertEqual(result["last_updated_timestamp_status"], "TIMEZONE_MISSING")
        self.assertIsNone(result["last_updated_age_seconds"])

    def test_dalalos_reads_standard_envelope_freshness_without_fabricating_reason(self):
        payload = dalalos_payload()
        payload["as_of"] = "2026-09-30"
        payload["cached_at"] = "2026-12-29T00:00:00Z"
        payload["data_age_seconds"] = 3600
        payload["stale"] = True
        payload["reason_code"] = "stale_cache"
        payload.pop("freshness", None)
        result = api_test.validate_dalalos_payload(payload, "ADANIPORTS")
        self.assertEqual(result["cache_freshness_status"], "STALE")
        self.assertEqual(result["data_age_seconds"], 3600)
        self.assertEqual(result["as_of"], "2026-09-30")
        self.assertEqual(result["reason_code"], "stale_cache")
        self.assertEqual(result["freshness_reason_codes"], [])


    def test_numeric_reconciliation_converts_declared_inr_crore_to_rupees(self):
        dalal = {
            "currency": "INR",
            "stale": False,
            "period_values": [{
                "period_end": "2026-09-30",
                "income": {
                    "revenue_from_operations": 3_306_010_000_000,
                    "interest_expense": 10_060_500_000,
                    "depreciation": 17_129_600_000,
                    "pretax_income": 386_130_000_000,
                    "pretax_income_after_associates": 386_130_000_000,
                    "net_income": 295_500_000_000,
                    "total_expenses": 3_000_410_000_000,
                },
                "balance_sheet": {
                    "total_assets": 22_750_330_000_000,
                    "total_debt": 4_053_220_000_000,
                },
                "cash_flow": {},
            }]
        }
        fincrux = {
            "unit_metadata": api_test._fincrux_unit_metadata(
                {"unit": "INR Crore", "statement_type": "consolidated"}, {}
            ),
            "section_matrix_metric_records": {
                "quarterly_results": [
                    {"metric": "Sales", "period": "2026-09-30", "value": 330601},
                    {"metric": "Interest", "period": "2026-09-30", "value": 1006},
                    {"metric": "Depreciation", "period": "2026-09-30", "value": 1713},
                    {"metric": "Profit before tax", "period": "2026-09-30", "value": 38613},
                    {"metric": "Net Profit", "period": "2026-09-30", "value": 29550},
                    {"metric": "Expenses", "period": "2026-09-30", "value": 273985},
                ],
                "balance_sheet": [
                    {"metric": "Total Assets", "period": "2026-09-30", "value": 2275033},
                    {"metric": "Borrowings", "period": "2026-09-30", "value": 405322},
                    {"metric": "Total Liabilities", "period": "2026-09-30", "value": 2275033},
                ],
            },
        }
        result = api_test.reconcile_financial_values(dalal, fincrux)
        rows = {
            (row["metric"], row["period"]): row
            for row in result["comparisons"] if row.get("period")
        }
        self.assertEqual(rows[("sales", "2026-09-30")]["status"], "NUMERIC_EQUAL")
        self.assertEqual(rows[("profit_before_tax", "2026-09-30")]["status"], "NUMERIC_EQUAL")
        self.assertEqual(rows[("interest", "2026-09-30")]["status"], "NUMERIC_MATCH_WITHIN_ROUNDING")
        self.assertEqual(rows[("depreciation", "2026-09-30")]["status"], "NUMERIC_MATCH_WITHIN_ROUNDING")
        self.assertEqual(rows[("total_assets", "2026-09-30")]["status"], "NUMERIC_EQUAL")
        self.assertEqual(
            rows[("net_profit", "2026-09-30")]["status"],
            "DEFINITION_REVIEW_WITH_NUMERIC_MATCH",
        )
        self.assertEqual(
            rows[("borrowings", "2026-09-30")]["status"],
            "DEFINITION_REVIEW_WITH_NUMERIC_MATCH",
        )
        self.assertTrue(any(
            row["metric"] == "expenses" and row["status"] == "NOT_COMPARABLE_DEFINITION"
            for row in result["non_comparable_metrics"]
        ))
        self.assertTrue(any(
            row["metric"] == "total_liabilities"
            and row["status"] == "NOT_COMPARABLE_DEFINITION"
            for row in result["non_comparable_metrics"]
        ))
        self.assertTrue(any(
            row["metric"] == "cash_flows"
            and row["status"] == "NOT_AVAILABLE_IN_DALALOS_QUARTERLY_RESPONSE"
            for row in result["non_comparable_metrics"]
        ))

    def test_live_style_cross_provider_evidence_infers_scale_without_calling_it_declared(self):
        # Values below are transcribed from sanitized ADANIPORTS live reports
        # (GitHub Actions runs 52447492983 and 52447568966, 2026-12-29).
        # The fixtures keep provider-declared units separate from inferred scale.
        periods = ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
        dalal_values = {
            "revenue_from_operations": [97_045_900_000, 107_375_800_000, 108_208_000_000, 113_404_000_000],
            "interest_expense": [9_797_200_000, 16_052_200_000, 10_871_700_000, 10_060_500_000],
            "depreciation": [13_843_100_000, 16_146_400_000, 17_112_700_000, 17_129_600_000],
            "pretax_income_after_associates": [36_107_200_000, 36_999_600_000, 43_073_100_000, 44_657_600_000],
            "net_income": [30_429_300_000, 33_083_000_000, 36_495_000_000, 36_824_400_000],
        }
        fincrux_values = {
            "Sales": [9705, 10738, 10821, 11340],
            "Interest": [980, 1605, 1087, 1006],
            "Depreciation": [1384, 1615, 1711, 1713],
            "Profit before tax": [3611, 3700, 4307, 4466],
            "Net Profit": [3043, 3308, 3650, 3682],
            "Expenses": [3919, 4718, 4568, 4534],
        }
        dalal_period_values = []
        for index, period in enumerate(periods):
            dalal_period_values.append({
                "period_end": period,
                "income": {
                    field: values[index]
                    for field, values in dalal_values.items()
                },
                "balance_sheet": (
                    {
                        "total_assets": 1_969_205_200_000,
                        "total_debt": 577_165_100_000,
                    }
                    if period == "2026-09-30" else {}
                ),
            })
        records = []
        for metric, values in fincrux_values.items():
            for index, period in enumerate(periods):
                records.append({"metric": metric, "period": period, "value": values[index]})
        dalal = {"currency": "INR", "stale": False, "period_values": dalal_period_values}
        fincrux = {
            "unit_metadata": api_test._fincrux_unit_metadata({}, {}),
            "section_matrix_metric_records": {
                "quarterly_results": records,
                "balance_sheet": [
                    {
                        "metric": "Total Assets", "period": "2026-09-30",
                        "value": 196921,
                    },
                    {
                        "metric": "Borrowings", "period": "2026-09-30",
                        "value": 65998,
                    },
                ],
            },
        }
        result = api_test.reconcile_financial_values(dalal, fincrux)
        self.assertEqual(result["unit_metadata"]["status"], "INFERRED_BY_CROSS_PROVIDER")
        self.assertEqual(result["unit_metadata"]["to_inr_multiplier"], 10_000_000)
        self.assertEqual(result["unit_metadata"]["evidence"]["matched_metric_count"], 4)
        self.assertEqual(result["unit_metadata"]["evidence"]["matched_period_count"], 4)
        self.assertEqual(result["unit_metadata"]["evidence"]["matched_value_count"], 16)
        self.assertLessEqual(
            result["unit_metadata"]["evidence"]["max_relative_difference"], 0.001
        )
        # Only the four quarterly income-statement anchors establish the
        # inferred scale. Net profit is shown as a definition-review metric,
        # but balance-sheet values remain unscaled until that section is
        # independently declared or corroborated.
        self.assertEqual(result["comparison_count"], 20)
        assets = next(row for row in result["comparisons"] if row["metric"] == "total_assets")
        self.assertEqual(assets["status"], "NOT_COMPARABLE_SECTION_SCALE_UNVERIFIED")
        borrowings = next(row for row in result["comparisons"] if row["metric"] == "borrowings")
        self.assertEqual(borrowings["status"], "NOT_COMPARABLE_SECTION_SCALE_UNVERIFIED")
        net_profit = next(
            row for row in result["comparisons"]
            if row["metric"] == "net_profit" and row["period"] == "2026-09-30"
        )
        self.assertEqual(net_profit["status"], "DEFINITION_REVIEW_WITH_NUMERIC_MATCH")
        pbt = next(row for row in result["comparisons"] if row["metric"] == "profit_before_tax")
        self.assertEqual(pbt["definition_status"], "MAPPED_PBT_AFTER_ASSOCIATES")
        self.assertEqual(pbt["numeric_status"], "NUMERIC_MATCH_WITHIN_ROUNDING")
        self.assertFalse(any(row["metric"] == "expenses" for row in result["comparisons"]))
        self.assertTrue(any(
            row["metric"] == "expenses"
            for row in result["non_comparable_metrics"]
        ))

    def test_fincrux_scale_without_currency_is_not_provider_declared_inr(self):
        result = api_test._fincrux_unit_metadata({"unit": "crore"}, {})
        self.assertEqual(result["status"], "UNKNOWN_OR_UNSUPPORTED")
        self.assertIsNone(result["currency"])
        self.assertIsNone(result["to_inr_multiplier"])

    def test_fincrux_explicit_foreign_currency_cannot_be_overridden_by_inference(self):
        dalal = {
            "currency": "INR",
            "period_values": [{
                "period_end": "2026-09-30",
                "income": {
                    "revenue_from_operations": 1_000_000_000,
                    "interest_expense": 100_000_000,
                    "depreciation": 100_000_000,
                    "pretax_income_after_associates": 200_000_000,
                },
                "balance_sheet": {},
            }]
        }
        fincrux = {
            "data_currency": "USD",
            "unit_metadata": {
                "status": "UNKNOWN_OR_UNSUPPORTED",
                "currency": "USD",
                "raw_unit": "USD crore",
            },
            "section_matrix_metric_records": {
                "quarterly_results": [
                    {"metric": metric, "period": "2026-09-30", "value": value}
                    for metric, value in (
                        ("Sales", 100), ("Interest", 10),
                        ("Depreciation", 10), ("Profit before tax", 20),
                    )
                ]
            },
        }
        inferred = api_test._infer_fincrux_unit_from_dalalos(dalal, fincrux)
        self.assertEqual(inferred["status"], "UNKNOWN_OR_UNSUPPORTED")
        self.assertIn("non-INR", inferred["reason"])

    def test_reconciliation_skips_explicitly_stale_dalalos_data(self):
        result = api_test.reconcile_financial_values(
            {"stale": True, "currency": "INR", "period_values": []},
            {"unit_metadata": {"status": "UNKNOWN_OR_UNSUPPORTED"}},
        )
        self.assertEqual(result["overall_status"], "SKIPPED_STALE_DALALOS_SOURCE")
        self.assertEqual(result["comparison_count"], 0)


    def test_reconciliation_blocks_when_dalalos_freshness_is_unknown(self):
        result = api_test.reconcile_financial_values(
            {"currency": "INR", "period_values": []},
            {"unit_metadata": {"status": "UNKNOWN_OR_UNSUPPORTED"}},
        )
        self.assertEqual(
            result["overall_status"], "SKIPPED_DALALOS_FRESHNESS_UNKNOWN"
        )
        self.assertEqual(result["comparison_count"], 0)

    def test_runner_rejects_malformed_symbol_instead_of_sanitizing_it(self):
        with patch.object(api_test.requests, "get") as get:
            with self.assertRaises(ValueError):
                api_test.run("NSE:RELIANCE", "consolidated")
        get.assert_not_called()

    def test_numeric_reconciliation_refuses_implicit_scale_assumptions(self):
        dalal = {
            "stale": False,
            "period_values": [{
                "period_end": "2026-09-30",
                "income": {"revenue_from_operations": 1_000_000},
                "balance_sheet": {},
            }]
        }
        fincrux = {
            "unit_metadata": api_test._fincrux_unit_metadata({}, {}),
            "section_matrix_metric_records": {
                "quarterly_results": [{
                    "metric": "Sales", "period": "2026-09-30", "value": 1
                }]
            },
        }
        result = api_test.reconcile_financial_values(dalal, fincrux)
        row = next(row for row in result["comparisons"] if row["metric"] == "sales")
        self.assertEqual(row["status"], "NOT_COMPARABLE_UNIT_UNKNOWN")
        self.assertEqual(result["overall_status"], "NO_SAFE_NUMERIC_COMPARISONS")

    def test_numeric_reconciliation_does_not_align_annual_cash_flow_to_quarter(self):
        dalal = {
            "stale": False,
            "period_values": [{
                "period_end": "2026-09-30",
                "income": {},
                "balance_sheet": {},
                "cash_flow": {},
            }]
        }
        fincrux = {
            "unit_metadata": api_test._fincrux_unit_metadata(
                {"unit": "INR crore"}, {}
            ),
            "section_matrix_metric_records": {
                "cash_flows": [{
                    "metric": "Cash from Operating Activity",
                    "period": "2026-09-30",
                    "value": 100,
                }]
            },
        }
        result = api_test.reconcile_financial_values(dalal, fincrux)
        self.assertTrue(any(
            row["status"] == "NOT_AVAILABLE_IN_DALALOS_QUARTERLY_RESPONSE"
            for row in result["non_comparable_metrics"]
        ))
        self.assertFalse(any(
            row["metric"] == "cash_flows" and row.get("status") == "NUMERIC_EQUAL"
            for row in result["comparisons"]
        ))

    def test_numeric_matrix_parser_preserves_large_integer_precision(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            ["Category", "Sep 2026"],
            ["Sales", "123,456,789,012,345"],
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        record = result["section_matrix_metric_records"]["quarterly_results"][0]
        self.assertEqual(record["value"], 123456789012345)
        self.assertIsInstance(record["value"], int)

    def test_fincrux_rejects_matrix_with_invalid_reporting_header(self):
        payload = fincrux_payload()
        payload["data"]["quarterly_results"] = [
            ["Category", "Period A", "Period B"],
            ["Sales", 100, 110],
            ["Expenses", 80],
        ]
        result = api_test.validate_fincrux_payload(payload, "ADANIPORTS")
        self.assertEqual(result["schema_status"], "PASS")
        self.assertEqual(result["financial_data_status"], "FINANCIAL_DATA_FAILED")
        self.assertEqual(result["quarterly_results_period_count"], 0)


if __name__ == "__main__":
    unittest.main()
