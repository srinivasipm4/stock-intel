import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from provider_quota import CircuitOpen, ProviderQuotaLedger, QuotaExceeded

IST = ZoneInfo("Asia/Kolkata")


class ProviderQuotaLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = ProviderQuotaLedger(Path(self.temp.name) / "quota.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_dalalos_monthly_and_fincrux_daily_windows_use_ist(self):
        before_midnight = datetime(2026, 12, 31, 23, 59, tzinfo=IST)
        after_midnight = datetime(2027, 1, 1, 0, 1, tzinfo=IST)
        self.ledger.reserve("dalalos", now=before_midnight)
        self.ledger.reserve("fincrux", now=before_midnight)
        self.assertEqual(self.ledger.usage("dalalos", now=after_midnight)["used"], 0)
        self.assertEqual(self.ledger.usage("fincrux", now=after_midnight)["used"], 0)

    def test_quota_cap_is_enforced_atomically(self):
        ledger = ProviderQuotaLedger(Path(self.temp.name) / "small.sqlite3",
                                     dalalos_monthly_cap=2)
        ledger.reserve("dalalos", 2)
        with self.assertRaises(QuotaExceeded):
            ledger.reserve("dalalos", 1)

    def test_rate_limit_opens_breaker_for_remaining_window(self):
        # Pin both sides of the midnight boundary. Do not depend on the
        # calendar date on which CI happens to execute this regression.
        before_midnight = datetime(2026, 12, 29, 23, 59, tzinfo=IST)
        after_midnight = datetime(2026, 12, 30, 0, 1, tzinfo=IST)
        self.assertTrue(
            self.ledger.record_http_outcome("fincrux", 429, now=before_midnight)
        )
        self.assertTrue(self.ledger.is_open("fincrux", now=before_midnight))
        with self.assertRaises(CircuitOpen):
            self.ledger.reserve("fincrux", now=before_midnight)
        self.assertFalse(self.ledger.is_open("fincrux", now=after_midnight))

    def test_auth_and_plan_limit_open_breaker_but_server_error_does_not(self):
        self.assertTrue(self.ledger.record_http_outcome("dalalos", 402))
        self.assertTrue(self.ledger.is_open("dalalos"))
        self.assertFalse(self.ledger.record_http_outcome("fincrux", 500))
        self.assertFalse(self.ledger.is_open("fincrux"))

    def test_reported_credit_charge_reconciles_reservation(self):
        window = self.ledger.reserve("dalalos", 1)
        self.ledger.reconcile_charge("dalalos", window, 1, 4)
        self.assertEqual(self.ledger.usage("dalalos")["used"], 4)

    def test_charge_above_cap_opens_breaker(self):
        ledger = ProviderQuotaLedger(Path(self.temp.name) / "limited.sqlite3",
                                     dalalos_monthly_cap=2)
        window = ledger.reserve("dalalos", 1)
        ledger.reconcile_charge("dalalos", window, 1, 3)
        self.assertTrue(ledger.is_open("dalalos"))

    def test_routine_target_preserves_priority_reserve(self):
        ledger = ProviderQuotaLedger(
            Path(self.temp.name) / "reserve.sqlite3",
            dalalos_monthly_cap=500,
            dalalos_routine_target=3,
        )
        ledger.reserve("dalalos", 3)
        with self.assertRaises(QuotaExceeded):
            ledger.reserve("dalalos", 1)
        ledger.reserve("dalalos", 1, priority=True)
        self.assertEqual(ledger.usage("dalalos")["used"], 4)

    def test_priority_request_still_cannot_exceed_hard_cap(self):
        ledger = ProviderQuotaLedger(
            Path(self.temp.name) / "hard-cap.sqlite3",
            dalalos_monthly_cap=2,
            dalalos_routine_target=1,
        )
        ledger.reserve("dalalos", 1, priority=True)
        ledger.reserve("dalalos", 1, priority=True)
        with self.assertRaises(QuotaExceeded):
            ledger.reserve("dalalos", 1, priority=True)

    def test_cache_is_reused_until_expiry(self):
        now = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
        key = self.ledger.cache_key("dalalos", "/stocks/ABC/financials",
                                    {"period_type": "quarterly", "basis": "consolidated"})
        self.ledger.cache_set(key, "dalalos", {"revenue": 123}, 60, now=now)
        self.assertEqual(self.ledger.cache_get(key, now=now), {"revenue": 123})
        expired = datetime(2026, 12, 29, 10, 2, tzinfo=IST)
        self.assertIsNone(self.ledger.cache_get(key, now=expired))

    def test_cache_key_is_order_independent_and_provider_specific(self):
        a = self.ledger.cache_key("dalalos", "/screen", {"b": 2, "a": 1})
        b = self.ledger.cache_key("dalalos", "/screen", {"a": 1, "b": 2})
        c = self.ledger.cache_key("fincrux", "/screen", {"a": 1, "b": 2})
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_credentials_are_not_needed_or_stored_in_cache_key(self):
        key1 = self.ledger.cache_key("fincrux", "/financials/ABC", {"basis": "consolidated"})
        key2 = self.ledger.cache_key("fincrux", "/financials/ABC", {"basis": "consolidated"})
        self.assertEqual(key1, key2)
        self.assertNotIn("api_key", key1)

    def test_connection_context_commits_and_closes_on_success(self):
        db_path = Path(self.temp.name) / "connection-success.sqlite3"
        conn = sqlite3.connect(db_path)
        with patch("provider_quota.sqlite3.connect", return_value=conn):
            with self.ledger._connection() as active:
                active.execute("CREATE TABLE lifecycle (value TEXT)")
                active.execute("INSERT INTO lifecycle VALUES ('committed')")

        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
        check = sqlite3.connect(db_path)
        try:
            self.assertEqual(check.execute("SELECT value FROM lifecycle").fetchone()[0], "committed")
        finally:
            check.close()

    def test_connection_context_rolls_back_and_closes_on_failure(self):
        db_path = Path(self.temp.name) / "connection-failure.sqlite3"
        setup = sqlite3.connect(db_path)
        try:
            setup.execute("CREATE TABLE lifecycle (value TEXT)")
            setup.commit()
        finally:
            setup.close()

        conn = sqlite3.connect(db_path)
        with patch("provider_quota.sqlite3.connect", return_value=conn):
            with self.assertRaisesRegex(RuntimeError, "injected failure"):
                with self.ledger._connection() as active:
                    active.execute("INSERT INTO lifecycle VALUES ('must roll back')")
                    raise RuntimeError("injected failure")

        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
        check = sqlite3.connect(db_path)
        try:
            rows = check.execute("SELECT value FROM lifecycle").fetchall()
        finally:
            check.close()
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
