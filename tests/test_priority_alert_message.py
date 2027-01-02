import unittest
from pathlib import Path

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")


class PriorityAlertMessageTests(unittest.TestCase):
    def test_alert_distinguishes_original_crossing_from_current_reading(self):
        self.assertIn('Original -20% crossing:', SOURCE)
        self.assertIn('Current weekly % change:', SOURCE)
        self.assertIn('stock.get("_priority_crossing_value")', SOURCE)
        self.assertIn('stock.get("_priority_crossing_date")', SOURCE)

    def test_retry_preserves_prior_event_value_and_date(self):
        self.assertIn('retry_priority = (', SOURCE)
        self.assertIn('parse_percentage(previous.get("weeklyChange"))', SOURCE)
        self.assertIn('_normalise_daily_log_date(previous.get("runDate"))', SOURCE)

    def test_pending_retry_uses_original_outbox_event_and_reuses_saved_analysis(self):
        self.assertIn("get_mainwatchlist_outbox_records(run_date)", SOURCE)
        self.assertIn('parse_percentage(outbox_record.get("eventValue"))', SOURCE)
        self.assertIn('crossing_date = _normalise_daily_log_date(outbox_record.get("eventDate"))', SOURCE)
        self.assertIn('allow_create=bool(stock.get("_allow_outbox_create", True))', SOURCE)
        self.assertIn('else previous_record', SOURCE)
        self.assertIn('if stock.get("_retry_priority")', SOURCE)
        self.assertIn('stock.get("_legacy_pending_without_outbox")', SOURCE)

    def test_alert_pending_retry_requires_durable_outbox_evidence(self):
        self.assertIn('if status == "ALERT_PENDING":', SOURCE)
        self.assertIn('if not isinstance(outbox_record, dict):', SOURCE)
        self.assertIn('parse_percentage(outbox_record.get("eventValue"))', SOURCE)
        self.assertIn('not outbox_record', SOURCE)
        self.assertIn('manual reconciliation is required', SOURCE)

    def test_alert_log_no_longer_labels_recovered_current_value_as_threshold_crossing(self):
        self.assertIn('original crossing=%s%% on %s; current weekly change=%.2f%%', SOURCE)
        self.assertNotIn('threshold crossed: -20% (weekly)', SOURCE.lower())


if __name__ == "__main__":
    unittest.main()
