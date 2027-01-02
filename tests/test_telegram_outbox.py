import ast
import logging
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")


class FakeResponse:
    def __init__(self, body, status_code=200):
        self.body = body
        self.status_code = status_code

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeRequests:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        if not self.responses:
            raise AssertionError("Unexpected HTTP request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def load_outbox_helpers(requests_client=None):
    wanted = {
        "TelegramOutboxError",
        "TelegramDeliveryUncertain",
        "telegram_outbox_request",
        "get_mainwatchlist_outbox_records",
        "reconcile_telegram_outbox",
        "redact_telegram_error",
        "mark_telegram_outbox_failure",
        "send_telegram_message",
        "parse_percentage",
        "_normalise_daily_log_date",
        "should_retry_mainwatchlist_priority",
    }
    tree = ast.parse(SOURCE)
    nodes = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in wanted
    ]
    namespace = {
        "requests": requests_client or FakeRequests([]),
        "logging": logging,
        "re": re,
        "datetime": datetime,
        "timedelta": timedelta,
        "timezone": timezone,
        "IST": timezone(timedelta(hours=5, minutes=30)),
        "ALERT_API_SECRET": "test-secret",
        "ALERT_WEB_APP_URL": "https://script.example.test/exec",
        "TELEGRAM_TOKEN": "test-bot-token",
        "TELEGRAM_CHAT_ID": "test-chat",
        "log_telegram_message": lambda *args, **kwargs: None,
    }
    module = ast.Module(body=nodes, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), "stock-intel.py", "exec"), namespace)
    return namespace


class TelegramOutboxDeliveryTests(unittest.TestCase):
    def test_new_delivery_uses_prepare_start_telegram_complete_order(self):
        requests_client = FakeRequests([
            FakeResponse({"success": True, "status": "CLAIMED", "claimToken": "claim-1", "pendingLevels": ["-2%"]}),
            FakeResponse({"success": True, "status": "REQUEST_STARTED", "attemptCount": 1}),
            FakeResponse({"ok": True, "result": {"message_id": 1234}}),
            FakeResponse({"success": True, "status": "SENT", "messageId": "1234", "deliveredLevels": ["-2%"], "sentAt": "2027-01-02T12:00:00Z"}),
        ])
        namespace = load_outbox_helpers(requests_client)
        result = namespace["send_telegram_message"](
            "Alert text",
            alert_key="watchlist|2027-01-02|NSE:ABC",
            source="WATCHLIST",
            stock_code="NSE:ABC",
            event_date="2027-01-02",
            event_value=-2.4,
            levels=["-2%"],
        )
        self.assertEqual(result["message_id"], 1234)
        self.assertEqual(result["delivered_levels"], ["-2%"])
        self.assertFalse(result["already_sent"])
        self.assertEqual(len(requests_client.calls), 4)
        self.assertEqual(
            [call["json"]["type"] for call in requests_client.calls if "type" in call["json"]],
            [
                "telegram_outbox_prepare",
                "telegram_outbox_start",
                "telegram_outbox_complete",
            ],
        )
        self.assertEqual(requests_client.calls[0]["json"]["secret"], "test-secret")
        self.assertEqual(requests_client.calls[0]["json"]["eventValue"], -2.4)
        self.assertEqual(requests_client.calls[0]["json"]["allowCreate"], True)
        self.assertIn("api.telegram.org", requests_client.calls[2]["url"])

    def test_existing_sent_record_is_reconciled_without_second_telegram_request(self):
        requests_client = FakeRequests([
            FakeResponse({
                "success": True,
                "status": "SENT",
                "messageId": "1234",
                "deliveredLevels": ["-2%", "-5%"],
                "sentAt": "2027-01-02T12:00:00Z",
            })
        ])
        namespace = load_outbox_helpers(requests_client)
        result = namespace["send_telegram_message"](
            "Alert text",
            alert_key="watchlist|2027-01-02|NSE:ABC",
            source="WATCHLIST",
            stock_code="NSE:ABC",
            event_date="2027-01-02",
            levels=["-2%", "-5%"],
        )
        self.assertEqual(result["message_id"], 1234)
        self.assertEqual(result["delivered_levels"], ["-2%", "-5%"])
        self.assertTrue(result["already_sent"])
        self.assertEqual(len(requests_client.calls), 1)
        self.assertNotIn("api.telegram.org", requests_client.calls[0]["url"])

    def test_ambiguous_network_failure_is_marked_unknown_and_never_retried(self):
        requests_client = FakeRequests([
            FakeResponse({"success": True, "status": "CLAIMED", "claimToken": "claim-2"}),
            FakeResponse({"success": True, "status": "REQUEST_STARTED"}),
            TimeoutError("socket timed out after request started"),
            FakeResponse({"success": True, "status": "UNKNOWN"}),
        ])
        namespace = load_outbox_helpers(requests_client)
        with self.assertRaises(namespace["TelegramDeliveryUncertain"]):
            namespace["send_telegram_message"](
                "Alert text",
                alert_key="mainwatchlist|2027-01-02|NSE:XYZ",
                source="MAINWATCHLIST",
                stock_code="NSE:XYZ",
                event_date="2027-01-02",
                event_value=-24.5,
                levels=[],
            )
        failure_call = requests_client.calls[-1]["json"]
        self.assertEqual(failure_call["type"], "telegram_outbox_fail")
        self.assertEqual(failure_call["failureClass"], "UNKNOWN")
        self.assertEqual(len(requests_client.calls), 4)

    def test_telegram_429_is_known_retryable_failure(self):
        requests_client = FakeRequests([
            FakeResponse({"success": True, "status": "CLAIMED", "claimToken": "claim-3"}),
            FakeResponse({"success": True, "status": "REQUEST_STARTED"}),
            FakeResponse({
                "ok": False,
                "error_code": 429,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 45},
            }, status_code=429),
            FakeResponse({"success": True, "status": "RETRYABLE_FAILED"}),
        ])
        namespace = load_outbox_helpers(requests_client)
        with self.assertRaises(namespace["TelegramOutboxError"]):
            namespace["send_telegram_message"](
                "Alert text",
                alert_key="watchlist|2027-01-02|NSE:ABC",
                source="WATCHLIST",
                stock_code="NSE:ABC",
                event_date="2027-01-02",
                event_value=-5.1,
                levels=["-5%"],
            )
        failure_call = requests_client.calls[-1]["json"]
        self.assertEqual(failure_call["failureClass"], "RETRYABLE")
        self.assertEqual(failure_call["retryAfterSeconds"], 45)

    def test_telegram_5xx_is_ambiguous_not_retryable(self):
        requests_client = FakeRequests([
            FakeResponse({"success": True, "status": "CLAIMED", "claimToken": "claim-4"}),
            FakeResponse({"success": True, "status": "REQUEST_STARTED"}),
            FakeResponse({"ok": False, "description": "Gateway error"}, status_code=502),
            FakeResponse({"success": True, "status": "UNKNOWN"}),
        ])
        namespace = load_outbox_helpers(requests_client)
        with self.assertRaises(namespace["TelegramDeliveryUncertain"]):
            namespace["send_telegram_message"](
                "Alert text",
                alert_key="mainwatchlist|2027-01-02|NSE:XYZ",
                source="MAINWATCHLIST",
                stock_code="NSE:XYZ",
                event_date="2027-01-02",
                event_value=-24.5,
                levels=[],
            )
        self.assertEqual(requests_client.calls[-1]["json"]["failureClass"], "UNKNOWN")

    def test_legacy_pending_without_outbox_record_is_not_sent(self):
        requests_client = FakeRequests([
            FakeResponse({
                "success": True,
                "status": "LEGACY_UNRECONCILED",
                "lastError": "manual reconciliation required",
            })
        ])
        namespace = load_outbox_helpers(requests_client)
        with self.assertRaises(namespace["TelegramDeliveryUncertain"]):
            namespace["send_telegram_message"](
                "Alert text",
                alert_key="mainwatchlist|2026-12-30|NSE:XYZ",
                source="MAINWATCHLIST",
                stock_code="NSE:XYZ",
                event_date="2026-12-30",
                event_value=-24.5,
                levels=[],
                allow_create=False,
            )
        self.assertEqual(len(requests_client.calls), 1)

    def test_mainwatchlist_outbox_list_uses_seven_day_window(self):
        requests_client = FakeRequests([
            FakeResponse({"success": True, "records": [{"stockCode": "NSE:XYZ"}]})
        ])
        namespace = load_outbox_helpers(requests_client)
        records = namespace["get_mainwatchlist_outbox_records"]("2027-01-02")
        self.assertEqual(records, [{"stockCode": "NSE:XYZ"}])
        payload = requests_client.calls[0]["json"]
        self.assertEqual(payload["fromDate"], "2026-12-26")
        self.assertEqual(payload["toDate"], "2027-01-02")

    def test_alert_pending_retry_requires_matching_outbox_crossing(self):
        namespace = load_outbox_helpers()
        retry = namespace["should_retry_mainwatchlist_priority"]
        previous = {
            "priority": "PRIORITY",
            "status": "ALERT_PENDING",
            "weeklyChange": -3.0,
            "runDate": "2027-01-01",
        }
        self.assertFalse(retry(previous, "2027-01-02"))
        self.assertTrue(retry(previous, "2027-01-02", {
            "eventDate": "2027-01-01",
            "eventValue": -24.5,
            "status": "UNKNOWN",
        }))
        self.assertFalse(retry(previous, "2027-01-09", {
            "eventDate": "2027-01-01",
            "eventValue": -24.5,
            "status": "UNKNOWN",
        }))



    def test_outbox_error_persistence_redacts_telegram_and_api_credentials(self):
        requests_client = FakeRequests([
            FakeResponse({"success": True, "status": "UNKNOWN"})
        ])
        namespace = load_outbox_helpers(requests_client)
        namespace["mark_telegram_outbox_failure"](
            "mainwatchlist|2027-01-02|NSE:ABC",
            "claim-1",
            "UNKNOWN",
            "request failed with test-bot-token and test-secret",
        )
        stored_error = requests_client.calls[0]["json"]["error"]
        self.assertNotIn("test-bot-token", stored_error)
        self.assertNotIn("test-secret", stored_error)
        self.assertIn("[REDACTED]", stored_error)

    def test_manual_reconciliation_requires_explicit_operator_decision(self):
        requests_client = FakeRequests([
            FakeResponse({"success": True, "status": "SENT", "messageId": "manual-1"})
        ])
        namespace = load_outbox_helpers(requests_client)
        result = namespace["reconcile_telegram_outbox"](
            "mainwatchlist|2027-01-02|NSE:ABC",
            "MARK_SENT",
            "manual-1",
        )
        self.assertEqual(result["status"], "SENT")
        payload = requests_client.calls[0]["json"]
        self.assertEqual(payload["type"], "telegram_outbox_reconcile")
        self.assertEqual(payload["confirm"], "MARK_SENT")
        self.assertEqual(payload["messageId"], "manual-1")

    def test_complete_failure_after_telegram_acceptance_is_ambiguous(self):
        requests_client = FakeRequests([
            FakeResponse({"success": True, "status": "CLAIMED", "claimToken": "claim-5"}),
            FakeResponse({"success": True, "status": "REQUEST_STARTED"}),
            FakeResponse({"ok": True, "result": {"message_id": 1235}}),
            FakeResponse({"error": "Apps Script unavailable"}, status_code=503),
        ])
        namespace = load_outbox_helpers(requests_client)
        with self.assertRaises(namespace["TelegramDeliveryUncertain"]):
            namespace["send_telegram_message"](
                "Alert text",
                alert_key="watchlist|2027-01-02|NSE:ABC",
                source="WATCHLIST",
                stock_code="NSE:ABC",
                event_date="2027-01-02",
                levels=["-2%"],
            )
        self.assertEqual(len(requests_client.calls), 4)
        self.assertIn("api.telegram.org", requests_client.calls[2]["url"])


if __name__ == "__main__":
    unittest.main()
