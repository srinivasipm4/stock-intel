import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dalalos_screen_pilot as pilot


class FakeResponse:
    def __init__(self, payload, status_code=200, headers=None):
        self._payload = payload
        self.status_code = status_code
        self.headers = headers or {}
        self.closed = False

    def json(self):
        return self._payload

    def close(self):
        self.closed = True


def page(rows, snapshot=77, has_more=False, total=2):
    return {
        "status": "success",
        "data": {
            "results": rows,
            "pagination": {
                "snapshot_id": snapshot,
                "has_more": has_more,
                "total_matches": total,
                "returned": len(rows),
            },
            "snapshot": {"id": snapshot, "computed_at": "2026-12-28T16:00:00Z"},
        },
        "stale": False,
        "as_of": "2026-12-28",
    }


class DalalScreenPilotTests(unittest.TestCase):
    def test_page_requires_snapshot_and_consistent_identity_schema(self):
        result = pilot.validate_screen_page(page([{"nse_symbol": "ABC", "isin": "INE000A01000"}]))
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["snapshot_id"], 77)
        mismatch = pilot.validate_screen_page(page([]), expected_snapshot_id=88)
        self.assertEqual(mismatch["status"], "SNAPSHOT_MISMATCH")

    def test_screen_pages_are_pinned_and_intersected_by_symbol_and_isin(self):
        responses = [
            FakeResponse(page([
                {"nse_symbol": "ABC", "isin": "INE000A01000", "roe": 0.2},
                {"nse_symbol": "OTHER", "isin": "INE000B01000", "roe": 0.3},
            ], has_more=True, total=3)),
            FakeResponse(page([
                {"nse_symbol": "XYZ", "isin": "INE000C01000", "roe": 0.25},
            ], has_more=False, total=3)),
        ]
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            "os.environ", {"DALAL_API_KEY": "test-key"}, clear=False
        ), patch.object(pilot.requests, "post", side_effect=responses) as post:
            report = pilot.run(
                "Return on capital employed > 15%",
                [{"symbol": "ABC", "isin": "INE000A01000"},
                 {"symbol": "XYZ", "isin": "INE000C01000"},
                 {"symbol": "MISSING", "isin": "INE000D01000"}],
                max_rows=3, page_size=2, ledger_path=Path(temp) / "quota.sqlite3",
            )
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["matched_watchlist_symbols"], ["ABC", "XYZ"])
        self.assertIn("MISSING", report["missing_watchlist_symbols_in_sample"])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].kwargs["json"]["offset"], 0)
        self.assertEqual(post.call_args_list[1].kwargs["json"]["offset"], 2)
        self.assertEqual(post.call_args_list[1].kwargs["json"]["snapshot_id"], 77)
        self.assertTrue(all(item.closed for item in responses))

    def test_page_requires_boolean_has_more_and_consistent_returned_count(self):
        malformed = page([{"nse_symbol": "ABC"}])
        malformed["data"]["pagination"]["has_more"] = "false"
        self.assertEqual(pilot.validate_screen_page(malformed)["status"], "SCHEMA_ERROR")
        malformed = page([{"nse_symbol": "ABC"}])
        malformed["data"]["pagination"]["returned"] = 0
        self.assertEqual(pilot.validate_screen_page(malformed)["status"], "SCHEMA_ERROR")

    def test_screen_does_not_match_watchlist_symbol_when_isin_disagrees(self):
        response = FakeResponse(page([
            {"nse_symbol": "ABC", "isin": "INE999Z01000", "roe": 0.2},
        ], total=1))
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            "os.environ", {"DALAL_API_KEY": "test-key"}, clear=False
        ), patch.object(pilot.requests, "post", return_value=response) as post:
            report = pilot.run(
                "ROE > 10%",
                [{"symbol": "ABC", "isin": "INE000A01000"}],
                max_rows=1, page_size=1, ledger_path=Path(temp) / "quota.sqlite3",
            )
        self.assertEqual(report["status"], "REVIEW_CONFLICTS")
        self.assertEqual(report["matched_watchlist_symbols"], [])
        self.assertEqual(report["identity_conflicts"][0]["type"], "WATCHLIST_SYMBOL_ISIN_MISMATCH")
        self.assertEqual(post.call_count, 1)

    def test_screen_does_not_match_watchlist_isin_when_symbol_disagrees(self):
        response = FakeResponse(page([
            {"nse_symbol": "OTHER", "isin": "INE000A01000", "roe": 0.2},
        ], total=1))
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            "os.environ", {"DALAL_API_KEY": "test-key"}, clear=False
        ), patch.object(pilot.requests, "post", return_value=response) as post:
            report = pilot.run(
                "ROE > 10%",
                [{"symbol": "ABC", "isin": "INE000A01000"}],
                max_rows=1, page_size=1, ledger_path=Path(temp) / "quota.sqlite3",
            )
        self.assertEqual(report["status"], "REVIEW_CONFLICTS")
        self.assertEqual(report["matched_watchlist_isins"], [])
        self.assertEqual(report["identity_conflicts"][0]["type"], "WATCHLIST_ISIN_SYMBOL_MISMATCH")
        self.assertEqual(post.call_count, 1)

    def test_conflicting_watchlist_symbol_to_isin_mapping_fails_before_provider_call(self):
        with patch.dict("os.environ", {"DALAL_API_KEY": "test-key"}, clear=False), patch.object(
            pilot.requests, "post"
        ) as post:
            report = pilot.run(
                "ROE > 10%",
                [{"symbol": "ABC", "isin": "INE000A01000"},
                 {"symbol": "ABC", "isin": "INE000B01000"}],
            )
        self.assertEqual(report["status"], "REVIEW_WATCHLIST_IDENTITY_CONFLICTS")
        self.assertEqual(report["pages_requested"], 0)
        post.assert_not_called()

    def test_screen_rejects_changed_snapshot_without_retry(self):
        responses = [
            FakeResponse(page([{"nse_symbol": "ABC", "isin": "INE000A01000"}], snapshot=77, has_more=True)),
            FakeResponse(page([{"nse_symbol": "XYZ", "isin": "INE000B01000"}], snapshot=78)),
        ]
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            "os.environ", {"DALAL_API_KEY": "test-key"}, clear=False
        ), patch.object(pilot.requests, "post", side_effect=responses) as post:
            report = pilot.run(
                "ROE > 10%", [{"symbol": "ABC"}, {"symbol": "XYZ"}],
                max_rows=2, page_size=1, ledger_path=Path(temp) / "quota.sqlite3",
            )
        self.assertEqual(report["status"], "SNAPSHOT_MISMATCH")
        self.assertEqual(post.call_count, 2)

    def test_missing_key_skips_without_network(self):
        with patch.dict("os.environ", {"DALAL_API_KEY": ""}, clear=False), patch.object(
            pilot.requests, "post"
        ) as post:
            report = pilot.run("ROE > 10%", [{"symbol": "ABC"}])
        self.assertEqual(report["status"], "SKIPPED_MISSING_SECRET")
        post.assert_not_called()

    def test_credit_reservation_scales_with_page_size_and_header_reconciles(self):
        with tempfile.TemporaryDirectory() as temp:
            ledger = pilot.ProviderQuotaLedger(Path(temp) / "quota.sqlite3")
            response = FakeResponse(page([{"nse_symbol": "ABC"}]), headers={
                "X-DalalOS-Credits-Charged": "3",
                "X-DalalOS-Credits-Remaining": "497",
            })
            with patch.object(pilot.requests, "post", return_value=response):
                status, payload, error, meta = pilot._request_page(
                    ledger, "test-key",
                    {"query": "ROE > 10%", "limit": 100, "offset": 0},
                )
            self.assertEqual(status, 200)
            self.assertIsNone(error)
            self.assertEqual(meta["quota_reserved"], 4)
            self.assertEqual(meta["credits_charged"], 3)
            self.assertEqual(ledger.usage("dalalos")["used"], 3)


if __name__ == "__main__":
    unittest.main()
