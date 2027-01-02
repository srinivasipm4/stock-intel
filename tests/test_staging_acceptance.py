import requests
import unittest
from pathlib import Path

from run_staging_acceptance import (
    CleanupFailure,
    STAGING_DEPLOYMENT_ID,
    STAGING_ENDPOINT,
    StagingAcceptanceError,
    cleanup_and_verify,
    cleanup_telegram_outbox_test,
    run_acceptance,
    run_persistent_acceptance,
    run_telegram_outbox_acceptance,
    staging_test_article_url,
    validate_configuration,
    validate_staging_endpoint,
)


PRODUCTION_HEAD_ID = "AKfycbzI4tMEEpCH9c5_vGsbApxbIMGE1lv5FNvDmENGrAY"
PRODUCTION_VERSION_ID = "AKfycbz8s2zmV_iJeHxdomgZZXmdJenr8C3ZAHuOkLb38I_B1uNwPWrzddYEzzolUmoCEbFG"
TEST_RUN_ID = "0123456789abcdef0123456789abcdef"
SECRET = "never-print-this-test-secret"
ARTICLE_URL = staging_test_article_url(TEST_RUN_ID)


class FakeResponse:
    def __init__(self, payload=None, status_code=200, json_error=None):
        self.payload = payload
        self.status_code = status_code
        self.json_error = json_error

    def json(self):
        if self.json_error:
            raise ValueError("response body contains no usable JSON")
        return self.payload


class FakeSession:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def post(self, url, *, json, timeout, allow_redirects):
        self.calls.append({
            "url": url,
            "json": json,
            "timeout": timeout,
            "allow_redirects": allow_redirects,
        })
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def inspect_response(records):
    return FakeResponse({"success": True, "records": records})


def cleanup_response(deleted=1):
    return FakeResponse({"success": True, "deleted": deleted})


class StagingEndpointSafetyTests(unittest.TestCase):
    def test_confirmed_version9_deployment_id_and_endpoint_are_canonical(self):
        expected_id = "AKfycbyqVES8EuUD43cpVJBfzlFUDksjsDBeQTY-ISLIACp6lAEhnJHphE9x3-QRBC8M3_K1"
        expected = f"https://script.google.com/macros/s/{expected_id}/exec"
        self.assertEqual(STAGING_DEPLOYMENT_ID, expected_id)
        self.assertEqual(validate_staging_endpoint(expected), expected)
        self.assertEqual(STAGING_ENDPOINT, expected)

    def test_runner_documents_current_version_and_preserves_version8_rollback(self):
        runner = Path("tests/run_staging_acceptance.py").read_text(encoding="utf-8")
        self.assertIn("currently points", runner)
        self.assertIn("immutable Apps Script version 9", runner)
        self.assertIn("Version 8 is retained as the rollback", runner)

    def test_production_head_and_versioned_deployments_are_rejected(self):
        for deployment_id in (PRODUCTION_HEAD_ID, PRODUCTION_VERSION_ID):
            with self.subTest(deployment_id=deployment_id):
                value = f"https://script.google.com/macros/s/{deployment_id}/exec"
                with self.assertRaises(StagingAcceptanceError):
                    validate_staging_endpoint(value)

    def test_generic_arbitrary_and_unrelated_urls_are_rejected(self):
        values = (
            "https://script.google.com/macros/s/anything/exec",
            "https://script.google.com/macros/s/AKfycbother/exec",
            "https://script.google.com/macros/s/AKfycbother/exec/",
            "https://script.googleusercontent.com/macros/s/" + STAGING_DEPLOYMENT_ID + "/exec",
            "https://evil.example/macros/s/" + STAGING_DEPLOYMENT_ID + "/exec",
            "https://script.google.com.evil.example/macros/s/" + STAGING_DEPLOYMENT_ID + "/exec",
            "http://script.google.com/macros/s/" + STAGING_DEPLOYMENT_ID + "/exec",
            STAGING_ENDPOINT + "?redirect=" + f"https://script.google.com/macros/s/{PRODUCTION_VERSION_ID}/exec",
            "https://user@script.google.com/macros/s/" + STAGING_DEPLOYMENT_ID + "/exec",
        )
        for value in values:
            with self.subTest(value=value):
                with self.assertRaises(StagingAcceptanceError):
                    validate_staging_endpoint(value)

    def test_missing_and_malformed_configuration_fails_without_disclosing_values(self):
        for endpoint in (None, "", "https://script.google.com/macros/s/*/exec", "not a url"):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(StagingAcceptanceError) as caught:
                    validate_configuration(endpoint, SECRET)
                self.assertNotIn(SECRET, str(caught.exception))

        with self.assertRaisesRegex(StagingAcceptanceError, "ALERT_API_SECRET is missing"):
            validate_configuration(STAGING_ENDPOINT, "")

    def test_invalid_endpoint_is_rejected_before_any_request(self):
        session = FakeSession([])
        with self.assertRaises(StagingAcceptanceError):
            run_acceptance(
                session,
                f"https://script.google.com/macros/s/{PRODUCTION_VERSION_ID}/exec",
                SECRET,
            )
        self.assertEqual(session.calls, [])

    def test_workflow_uses_shared_validator_before_live_acceptance(self):
        workflow = Path(".github/workflows/apps-script-staging-smoke.yml").read_text(encoding="utf-8")
        validate_command = "python tests/run_staging_acceptance.py validate"
        accept_command = "python tests/run_staging_acceptance.py accept"
        self.assertIn("environment: staging", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertLess(workflow.index(validate_command), workflow.index(accept_command))
        self.assertNotIn("curl ", workflow)


class StagingCleanupSafetyTests(unittest.TestCase):
    def test_cleanup_success_is_acknowledged_and_post_verified(self):
        session = FakeSession([cleanup_response(1), inspect_response([])])
        deleted = cleanup_and_verify(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID)
        self.assertEqual(deleted, 1)
        self.assertEqual(
            [call["json"]["type"] for call in session.calls],
            ["staging_test_cleanup", "staging_test_inspect"],
        )
        self.assertTrue(all(call["url"] == STAGING_ENDPOINT for call in session.calls))
        self.assertTrue(all(call["json"]["testRunId"] == TEST_RUN_ID for call in session.calls))

    def test_failed_cleanup_response_retries_once_and_verifies_removal(self):
        session = FakeSession([
            FakeResponse({"success": False, "error": "temporary cleanup failure"}),
            inspect_response([{"articleUrl": ARTICLE_URL}]),
            cleanup_response(1),
            inspect_response([]),
        ])
        self.assertEqual(cleanup_and_verify(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID), 1)
        self.assertEqual(
            [call["json"]["type"] for call in session.calls],
            ["staging_test_cleanup", "staging_test_inspect"] * 2,
        )

    def test_cleanup_http_429_is_not_retried(self):
        session = FakeSession([FakeResponse({"error": "rate limited"}, status_code=429)])
        with self.assertRaisesRegex(CleanupFailure, "HTTP 429; no retry"):
            cleanup_and_verify(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID)
        self.assertEqual(len(session.calls), 1)

    def test_cleanup_http_5xx_gets_one_safe_retry(self):
        session = FakeSession([
            FakeResponse({}, status_code=503),
            inspect_response([{"articleUrl": ARTICLE_URL}]),
            cleanup_response(1),
            inspect_response([]),
        ])
        self.assertEqual(cleanup_and_verify(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID), 1)
        self.assertEqual(sum(call["json"]["type"] == "staging_test_cleanup" for call in session.calls), 2)

    def test_malformed_success_response_gets_one_safe_retry(self):
        session = FakeSession([
            FakeResponse(json_error=True),
            inspect_response([{"articleUrl": ARTICLE_URL}]),
            cleanup_response(1),
            inspect_response([]),
        ])
        self.assertEqual(cleanup_and_verify(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID), 1)
        self.assertEqual(sum(call["json"]["type"] == "staging_test_cleanup" for call in session.calls), 2)

    def test_two_failed_cleanup_attempts_report_uuid_and_no_secret(self):
        session = FakeSession([
            FakeResponse({"success": False}),
            inspect_response([{"articleUrl": ARTICLE_URL}]),
            FakeResponse({"success": False}),
            inspect_response([{"articleUrl": ARTICLE_URL}]),
        ])
        with self.assertRaises(CleanupFailure) as caught:
            cleanup_and_verify(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID)
        self.assertIn(TEST_RUN_ID, str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))

    def test_preexisting_uuid_record_is_preserved_and_no_write_is_sent(self):
        session = FakeSession([inspect_response([{
            "articleUrl": ARTICLE_URL,
            "headline": "pre-existing record",
            "source": "Existing Source",
        }])])
        with self.assertRaisesRegex(StagingAcceptanceError, "refusing to alter pre-existing rows"):
            run_persistent_acceptance(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID)
        self.assertEqual([call["json"]["type"] for call in session.calls], ["staging_test_inspect"])

    def test_partial_append_failure_runs_scoped_cleanup_and_verifies_absence(self):
        session = FakeSession([
            inspect_response([]),
            requests.Timeout("simulated response loss after append"),
            cleanup_response(1),
            inspect_response([]),
        ])
        with self.assertRaisesRegex(StagingAcceptanceError, "Scoped cleanup completed"):
            run_persistent_acceptance(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID)
        self.assertEqual(
            [call["json"]["type"] for call in session.calls],
            ["staging_test_inspect", "news_batch", "staging_test_cleanup", "staging_test_inspect"],
        )
        self.assertTrue(all(call["json"].get("testRunId", TEST_RUN_ID) == TEST_RUN_ID for call in session.calls))

    def test_test_run_uuid_is_canonical_and_other_uuid_is_never_cleaned(self):
        with self.assertRaises(StagingAcceptanceError):
            staging_test_article_url("0123456789ABCDEF0123456789ABCDEF")
        other_id = "fedcba9876543210fedcba9876543210"
        other_article = staging_test_article_url(other_id)
        session = FakeSession([cleanup_response(0), inspect_response([])])
        cleanup_and_verify(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID)
        self.assertNotEqual(ARTICLE_URL, other_article)
        self.assertTrue(all(call["json"]["testRunId"] == TEST_RUN_ID for call in session.calls))



class TelegramOutboxStagingAcceptanceTests(unittest.TestCase):
    def test_outbox_acceptance_checks_claim_send_completion_dedupe_and_cleanup(self):
        session = FakeSession([
            FakeResponse({"success": True, "created": True}),
            FakeResponse({
                "success": True,
                "status": "CLAIMED",
                "claimToken": "staging-claim",
                "pendingLevels": ["-2%"],
            }),
            FakeResponse({"success": True, "status": "REQUEST_STARTED"}),
            FakeResponse({
                "success": True,
                "status": "SENT",
                "messageId": f"staging-test-{TEST_RUN_ID}",
                "deliveredLevels": ["-2%"],
            }),
            FakeResponse({
                "success": True,
                "status": "SENT",
                "messageId": f"staging-test-{TEST_RUN_ID}",
                "deliveredLevels": ["-2%"],
                "eventValue": -2.4,
            }),
            FakeResponse({
                "success": True,
                "status": "SENT",
                "messageId": f"staging-test-{TEST_RUN_ID}",
            }),
            cleanup_response(1),
            FakeResponse({"success": True, "status": "NOT_FOUND"}),
        ])
        run_telegram_outbox_acceptance(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID)
        types = [call["json"]["type"] for call in session.calls]
        self.assertEqual(
            types,
            [
                "telegram_outbox_init",
                "telegram_outbox_prepare",
                "telegram_outbox_start",
                "telegram_outbox_complete",
                "telegram_outbox_get",
                "telegram_outbox_prepare",
                "staging_test_outbox_cleanup",
                "telegram_outbox_get",
            ],
        )
        self.assertTrue(all(call["url"] == STAGING_ENDPOINT for call in session.calls))
        self.assertTrue(all(call["json"]["secret"] == SECRET for call in session.calls))
        self.assertFalse(any("api.telegram.org" in call["url"] for call in session.calls))
        prepare = session.calls[1]["json"]
        self.assertTrue(prepare["alertKey"].startswith("watchlist|"))
        self.assertEqual(prepare["source"], "WATCHLIST")
        self.assertEqual(prepare["levels"], ["-2%"])
        self.assertEqual(prepare["eventValue"], -2.4)
        self.assertEqual(prepare["message"], f"STAGING_OUTBOX_TEST:{TEST_RUN_ID}")

    def test_outbox_acceptance_cleans_up_after_interrupted_prepare(self):
        session = FakeSession([
            FakeResponse({"success": True, "created": True}),
            requests.Timeout("simulated response loss after outbox row creation"),
            cleanup_response(1),
            FakeResponse({"success": True, "status": "NOT_FOUND"}),
        ])
        with self.assertRaisesRegex(StagingAcceptanceError, "outbox test row was removed"):
            run_telegram_outbox_acceptance(session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID)
        self.assertEqual(
            [call["json"]["type"] for call in session.calls],
            [
                "telegram_outbox_init",
                "telegram_outbox_prepare",
                "staging_test_outbox_cleanup",
                "telegram_outbox_get",
            ],
        )

    def test_outbox_cleanup_does_not_accept_http_429_or_retry(self):
        session = FakeSession([
            FakeResponse({"error": "rate limited"}, status_code=429)
        ])
        with self.assertRaisesRegex(CleanupFailure, "HTTP 429; no retry"):
            cleanup_telegram_outbox_test(
                session, STAGING_ENDPOINT, SECRET, TEST_RUN_ID, "2027-01-02"
            )
        self.assertEqual(len(session.calls), 1)

if __name__ == "__main__":
    unittest.main()
