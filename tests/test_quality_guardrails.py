import ast
import logging
import re
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import requests

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
FUNCTION_NAMES = {
    "parse_percentage", "audit_mainwatchlist_rows",
    "has_new_weekly_decline_crossing", "should_retry_mainwatchlist_priority",
    "calculate_mainwatchlist_daily_batch_size",
    "_normalise_daily_log_date",
    "_news_usage_entry", "_news_provider_is_disabled",
    "_record_news_provider_failure", "_get_ai_error_status_code",
}
ASSIGN_NAMES = {"NEWS_PROVIDER_USAGE", "NEWS_PROVIDER_DISABLED", "MAINWATCHLIST_ROTATION_DAYS"}
nodes = []
for node in TREE.body:
    if isinstance(node, ast.FunctionDef) and node.name in FUNCTION_NAMES:
        nodes.append(node)
    elif isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id in ASSIGN_NAMES
        for target in node.targets
    ):
        nodes.append(node)
NAMESPACE = {
    "logging": logging, "datetime": datetime, "requests": requests,
    "re": __import__("re"),
}
exec(compile(ast.Module(body=nodes, type_ignores=[]), "stock-intel.py", "exec"), NAMESPACE)

class MainWatchlistDataQualityTests(unittest.TestCase):
    def test_blank_and_duplicate_codes_removed_invalid_change_retained(self):
        rows = [
            {"CODE": "NSE:ABC", "Weekly % Change": "-2%"},
            {"CODE": "", "Weekly % Change": "-4%"},
            {"CODE": "NSE:ABC", "Weekly % Change": "-5%"},
            {"CODE": "NSE:XYZ", "Weekly % Change": "N/A"},
        ]
        result = NAMESPACE["audit_mainwatchlist_rows"](rows)
        self.assertEqual([row["CODE"] for row in result], ["NSE:ABC", "NSE:XYZ"])

    def test_percentage_parser_handles_unicode_minus_and_decimal(self):
        parse = NAMESPACE["parse_percentage"]
        self.assertEqual(parse("−20.5%"), -20.5)
        self.assertEqual(parse("-0.20"), -20.0)
        self.assertIsNone(parse("not available"))

class WeeklyThresholdCrossingTests(unittest.TestCase):
    def test_first_breach_triggers(self):
        self.assertTrue(NAMESPACE["has_new_weekly_decline_crossing"]("-21%", None, "", "2026-12-24"))

    def test_existing_breach_within_seven_days_does_not_repeat(self):
        self.assertFalse(NAMESPACE["has_new_weekly_decline_crossing"]("-23%", "-21%", "2026-12-20", "2026-12-24"))

    def test_recovery_then_new_breach_triggers(self):
        self.assertTrue(NAMESPACE["has_new_weekly_decline_crossing"]("-22%", "-18%", "2026-12-20", "2026-12-24"))

    def test_old_breach_does_not_suppress_new_alert(self):
        self.assertTrue(NAMESPACE["has_new_weekly_decline_crossing"]("-22%", "-25%", "2026-12-10", "2026-12-24"))

    def test_above_threshold_does_not_trigger(self):
        self.assertFalse(NAMESPACE["has_new_weekly_decline_crossing"]("-19.9%", "-18%", "2026-12-20", "2026-12-24"))

class NewsProviderCircuitBreakerTests(unittest.TestCase):
    def setUp(self):
        NAMESPACE["NEWS_PROVIDER_USAGE"].clear()
        NAMESPACE["NEWS_PROVIDER_DISABLED"].clear()

    def test_rate_limit_opens_run_level_breaker_and_counts_skip(self):
        response = SimpleNamespace(status_code=429, headers={})
        error = requests.exceptions.HTTPError("429 rate limit", response=response)
        NAMESPACE["_record_news_provider_failure"]("Tavily", error)
        self.assertTrue(NAMESPACE["_news_provider_is_disabled"]("Tavily"))
        self.assertEqual(NAMESPACE["NEWS_PROVIDER_USAGE"]["Tavily"]["rate_limited"], 1)
        self.assertEqual(NAMESPACE["NEWS_PROVIDER_USAGE"]["Tavily"]["skipped"], 1)

    def test_server_error_is_counted_without_opening_breaker(self):
        response = SimpleNamespace(status_code=503, headers={})
        error = requests.exceptions.HTTPError("503 unavailable", response=response)
        NAMESPACE["_record_news_provider_failure"]("Marketaux", error)
        self.assertFalse(NAMESPACE["_news_provider_is_disabled"]("Marketaux"))
        self.assertEqual(NAMESPACE["NEWS_PROVIDER_USAGE"]["Marketaux"]["failures"], 1)

class AnalysisPromptGuardrailTests(unittest.TestCase):
    def test_prompt_separates_facts_claims_interpretations_and_unknowns(self):
        for label in ("CONFIRMED FACTS", "MANAGEMENT / THIRD-PARTY CLAIMS", "ANALYST INTERPRETATION", "UNKNOWN / NOT DISCLOSED"):
            self.assertIn(label, SOURCE)

    def test_prompt_classifies_financial_amounts_and_disclaims_aggregation(self):
        for label in ("order/contract value", "project cost", "capex/investment", "revenue", "profit", "debt", "penalty/claim"):
            self.assertIn(label, SOURCE)
        self.assertIn("Do not aggregate amounts from separate disclosures.", SOURCE)


class AppsScriptDeploymentGateTests(unittest.TestCase):
    def test_mainwatchlist_temporary_resume_does_not_change_apps_script_sources(self):
        workflow = Path(".github/workflows/stock-intel.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "30 11 * * 1-5"', workflow)
        self.assertIn("MainWatchlist daily batch resumed by explicit user instruction", workflow)
        self.assertNotIn("Block MainWatchlist until staging and production Apps Script are confirmed", workflow)
        self.assertNotIn("MAINWATCHLIST_APPS_SCRIPT_STAGING_CONFIRMED != 'true'", workflow)
        self.assertNotIn("MAINWATCHLIST_APPS_SCRIPT_PRODUCTION_DEPLOYED != 'true'", workflow)
        self.assertTrue(Path("apps_script/production/Code.gs").is_file())
        self.assertTrue(Path("apps_script/staging/Code.gs").is_file())


class AppsScriptRouteContractTests(unittest.TestCase):
    def test_python_apps_script_routes_are_present_and_production_safe(self):
        apps_script = Path("apps_script/production/Code.gs").read_text(encoding="utf-8")
        self.assertIn('"type": "news_batch"', SOURCE)
        self.assertIn('data.type === "news_batch"', apps_script)
        self.assertIn('"type": "provider_usage_reserve"', SOURCE)
        self.assertIn('data.type === "provider_usage_reserve"', apps_script)
        self.assertNotIn("staging_test_inspect", apps_script)
        self.assertNotIn("staging_test_cleanup", apps_script)

    def test_standalone_and_date_handling_guardrails_are_present(self):
        apps_script = Path("apps_script/production/Code.gs").read_text(encoding="utf-8")
        self.assertNotIn("getActiveSpreadsheet", apps_script)
        self.assertIn('SPREADSHEET_TIMEZONE: "Asia/Kolkata"', apps_script)
        self.assertIn('const timezone = CONFIG.SPREADSHEET_TIMEZONE || "Asia/Kolkata"', apps_script)
        self.assertIn('Utilities.formatDate(value, timezone, "yyyy-MM-dd")', apps_script)
        self.assertIn('if (/[zZ]|[+-]\\d{2}:?\\d{2}$/.test(dateText))', apps_script)
        self.assertIn('Utilities.formatDate(nowDate, "Asia/Kolkata", "yyyyMM")', apps_script)
        self.assertIn("VOLUME_FAILED_TICKERS", apps_script)
        self.assertIn('SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "1O6hiefoF3IlStKFJrC7RD827GsOC5asWbEht6Sw_SC8")', SOURCE)

    def test_news_batch_writer_reconciles_all_submitted_rows(self):
        start = SOURCE.index("def record_news_articles_batch(")
        end = SOURCE.index("def record_news_sentiment(", start)
        body = SOURCE[start:end]
        self.assertIn('result.get("rejected", -1)', body)
        self.assertIn("appended + merged + rejected != len(payload_articles)", body)
        self.assertIn('total["success"] = total["rejected"] == 0', body)
        self.assertIn("math.isfinite(relevance_score)", body)
        self.assertIn('article.get("link") or ""', body)
        self.assertIn('article.get("alert_status") or "COLLECTED"', body)
        self.assertIn('rejected=%s success=%s', SOURCE)
        self.assertIn('"rejected": 0', SOURCE)

    def test_production_and_staging_sheet_ids_match_their_owners(self):
        production = Path("apps_script/production/Code.gs").read_text(encoding="utf-8")
        staging = Path("apps_script/staging/Code.gs").read_text(encoding="utf-8")
        workflow = Path(".github/workflows/apps-script-staging-smoke.yml").read_text(encoding="utf-8")
        production_id = re.search(r'SPREADSHEET_ID:\s*"([^"]+)"', production).group(1)
        staging_id = re.search(r'SPREADSHEET_ID:\s*"([^"]+)"', staging).group(1)
        python_default = re.search(r'SHEET_ID = os.getenv\("GOOGLE_SHEET_ID", "([^"]+)"\)', SOURCE).group(1)
        workflow_staging_id = re.search(r'GOOGLE_SHEET_ID:\s*"([^"]+)"', workflow).group(1)
        self.assertEqual(production_id, python_default)
        self.assertEqual(staging_id, workflow_staging_id)

if __name__ == "__main__":
    unittest.main()


class MainWatchlistAiQueueGuardrailTests(unittest.TestCase):
    def test_fresh_crossing_check_precedes_priority_queue_and_ai(self):
        start = SOURCE.index("def run_daily_mainwatchlist_batch():")
        end = SOURCE.index("# Main alert engine", start)
        body = SOURCE[start:end]
        self.assertLess(body.index("has_new_weekly_decline_crossing("), body.index("select_mainwatchlist_batch("))
        self.assertLess(body.index("select_mainwatchlist_batch("), body.index("analyze_weekly_stock_change("))
        self.assertIn("calculate_mainwatchlist_daily_batch_size(", body)
        self.assertIn("priority fresh -20%% crossings/retries", body)
        self.assertIn("for archive_stock in all_stocks:", body)

    def test_mainwatchlist_refreshes_market_snapshot_after_slow_news_collection(self):
        start = SOURCE.index("def run_daily_mainwatchlist_batch():")
        end = SOURCE.index("# Main alert engine", start)
        body = SOURCE[start:end]
        collection = body.index("daily_news = collect_daily_batch_news(all_stocks)")
        refresh = body.index(
            "all_stocks = prioritise_main_watchlist_stocks(",
            collection
        )
        priority_check = body.index("has_new_weekly_decline_crossing(", refresh)
        self.assertLess(collection, refresh)
        self.assertLess(refresh, priority_check)
        self.assertIn("Refreshed MainWatchlist snapshot after news collection", body)

    def test_mainwatchlist_alert_is_persisted_pending_before_send(self):
        start = SOURCE.index("def run_daily_mainwatchlist_batch():")
        end = SOURCE.index("# Main alert engine", start)
        body = SOURCE[start:end]
        self.assertLess(body.index('"ALERT_PENDING"'), body.index("send_telegram_message("))
        self.assertIn('if crossed_weekly_threshold:', body)
        self.assertIn('today_record.get("status") == "TELEGRAM_SENT"', body)
        self.assertIn('stock.get("_legacy_pending_without_outbox")', body)

    def test_mainwatchlist_news_archive_does_not_run_broad_sentiment_ai(self):
        start = SOURCE.index("def run_daily_mainwatchlist_batch():")
        end = SOURCE.index("# Main alert engine", start)
        body = SOURCE[start:end]
        self.assertNotIn("analyze_news_sentiment(", body)
        self.assertIn("record_news_articles_batch(archive_rows, chunk_size=100)", body)
        self.assertIn("archive_rows.append(article)", body)
        self.assertIn("def record_news_article(article):", SOURCE)
        self.assertIn("matched_news_by_code = {}", body)
        self.assertLess(
            body.index("record_news_articles_batch(archive_rows, chunk_size=100)"),
            body.index("for stock in stocks:")
        )
        self.assertLess(
            body.index("record_news_articles_batch(archive_rows, chunk_size=100)"),
            body.index("analyze_weekly_stock_change(")
        )

class MainWatchlistPriorityRetryTests(unittest.TestCase):
    def test_ai_failure_retries_priority_event_within_seven_days(self):
        prior = {"priority": "PRIORITY", "status": "ERROR", "runDate": "2026-12-24", "weeklyChange": "-22.5%"}
        self.assertTrue(NAMESPACE["should_retry_mainwatchlist_priority"](prior, "2026-12-25"))

    def test_analysis_saved_but_alert_not_sent_retries_priority_event(self):
        prior = {"priority": "PRIORITY", "status": "ANALYSED", "runDate": "2026-12-24", "weeklyChange": "-22.5%"}
        self.assertTrue(NAMESPACE["should_retry_mainwatchlist_priority"](prior, "2026-12-26"))

    def test_confirmed_or_uncertain_delivery_is_not_retried(self):
        for status in ("TELEGRAM_SENT", "ALERT_PENDING"):
            prior = {"priority": "PRIORITY", "status": status, "runDate": "2026-12-24"}
            self.assertFalse(NAMESPACE["should_retry_mainwatchlist_priority"](prior, "2026-12-25"))

    def test_priority_retry_expires_after_seven_days(self):
        prior = {"priority": "PRIORITY", "status": "ERROR", "runDate": "2026-12-10", "weeklyChange": "-22.5%"}
        self.assertFalse(NAMESPACE["should_retry_mainwatchlist_priority"](prior, "2026-12-18"))

    def test_priority_retry_requires_original_threshold_evidence(self):
        for value in ("-18.43%", "", "N/A"):
            prior = {
                "priority": "PRIORITY", "status": "ANALYSED",
                "runDate": "2026-12-24", "weeklyChange": value
            }
            self.assertFalse(
                NAMESPACE["should_retry_mainwatchlist_priority"](prior, "2026-12-26")
            )

    def test_priority_retry_accepts_recovered_stock_if_original_breach_is_saved(self):
        prior = {
            "priority": "PRIORITY", "status": "ANALYSED",
            "runDate": "2026-12-24", "weeklyChange": "-22.53%"
        }
        self.assertTrue(
            NAMESPACE["should_retry_mainwatchlist_priority"](prior, "2026-12-26")
        )


class MainWatchlistFortnightlyRotationTests(unittest.TestCase):
    def test_dynamic_daily_quota_covers_universe_within_fourteen_days(self):
        calculate = NAMESPACE["calculate_mainwatchlist_daily_batch_size"]
        self.assertEqual(calculate(210, 14), 15)
        self.assertEqual(calculate(201, 14), 15)
        self.assertEqual(calculate(250, 14), 18)
        self.assertEqual(calculate(1, 14), 1)
        self.assertEqual(calculate(0, 14), 0)

    def test_priority_queue_precedes_dynamic_normal_rotation(self):
        start = SOURCE.index("def run_daily_mainwatchlist_batch():")
        end = SOURCE.index("# Main alert engine", start)
        body = SOURCE[start:end]
        priority_check = body.index("has_new_weekly_decline_crossing(")
        rotation = body.index("select_mainwatchlist_batch(")
        ai_loop = body.index("for stock in stocks:", rotation)
        ai_call = body.index("analyze_weekly_stock_change(", ai_loop)
        self.assertLess(priority_check, rotation)
        self.assertLess(rotation, ai_loop)
        self.assertLess(ai_loop, ai_call)
        self.assertIn("max_normal_stocks=normal_batch_size", body)

    def test_news_archive_covers_full_universe_without_sentiment_ai(self):
        start = SOURCE.index("def run_daily_mainwatchlist_batch():")
        end = SOURCE.index("# Main alert engine", start)
        body = SOURCE[start:end]
        self.assertIn('for archive_stock in all_stocks:', body)
        self.assertIn('record_news_articles_batch(archive_rows, chunk_size=100)', body)
        self.assertIn('for archive_stock in all_stocks:', body)
        self.assertIn('def record_news_article(article):', SOURCE)
        self.assertNotIn('analyze_news_sentiment(', body)
