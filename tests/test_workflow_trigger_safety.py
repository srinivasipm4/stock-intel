"""Guard the boundary between mandatory offline CI and optional live checks."""

from pathlib import Path
import re
import unittest


WORKFLOWS = Path(".github/workflows")


def job_block(source: str, job_id: str) -> str:
    jobs = source.split("jobs:", 1)[1]
    match = re.search(
        rf"(?ms)^  {re.escape(job_id)}:\n(.*?)(?=^  [a-zA-Z0-9_-]+:\n|\Z)",
        jobs,
    )
    if not match:
        raise AssertionError(f"Missing workflow job: {job_id}")
    return match.group(1)


class WorkflowTriggerSafetyTests(unittest.TestCase):
    cases = (
        (
            "hdfcbank-cached-xbrl-retry.yml",
            "hdfc-cached-xbrl-retry",
            "test_hdfcbank_cached_xbrl_retry.py",
            "live-validation",
            "run: python hdfcbank_cached_xbrl_retry.py",
            "run_live_validation",
        ),
        (
            "news-source-validation.yml",
            "news-source-qualification",
            "test_news_source_validation.py",
            "live-qualification",
            "run: python news_source_validation.py",
            "run_live_qualification",
        ),
        (
            "rss-cache-validation.yml",
            "rss-cache-tests",
            "test_exchange_news_parser.py",
            "live-validation",
            "https://www.rbi.org.in/pressreleases_rss.xml",
            "run_live_validation",
        ),
        (
            "xbrl-facts-validation.yml",
            "xbrl-facts-tests",
            "test_financial_facts.py",
            "live-validation",
            "run: python reliance_xbrl_live_probe.py",
            "run_live_validation",
        ),
    )

    def test_live_probe_commands_are_manual_and_offline_tests_remain_pr_gated(self):
        for filename, offline_id, offline_token, live_id, live_token, input_name in self.cases:
            with self.subTest(workflow=filename):
                source = (WORKFLOWS / filename).read_text(encoding="utf-8")
                triggers = source.split("permissions:", 1)[0]
                self.assertIn("pull_request:", triggers)
                self.assertIn("workflow_dispatch:", triggers)
                self.assertIn(f"{input_name}:", triggers)
                self.assertIn("default: false", triggers)

                offline = job_block(source, offline_id)
                self.assertIn(offline_token, offline)
                self.assertIn("Run", offline)
                self.assertNotIn(live_token, offline)

                live = job_block(source, live_id)
                self.assertIn("github.event_name == 'workflow_dispatch'", live)
                self.assertIn(f"inputs.{input_name}", live)
                self.assertIn(live_token, live)

    def test_newsapi_secret_is_scoped_to_manual_live_qualification(self):
        source = (WORKFLOWS / "news-source-validation.yml").read_text(encoding="utf-8")
        self.assertNotIn("NEWSAPI_KEY:", source.split("jobs:", 1)[0])
        self.assertIn("NEWSAPI_KEY: ${{ secrets.NEWSAPI_KEY }}", job_block(source, "live-qualification"))

    def test_rss_cache_restore_strategy_is_preserved_in_offline_and_live_jobs(self):
        source = (WORKFLOWS / "rss-cache-validation.yml").read_text(encoding="utf-8")
        for job_id in ("rss-cache-tests", "live-validation"):
            block = job_block(source, job_id)
            self.assertIn("actions/cache@v4", block)
            self.assertIn("stock-intel-rss-${{ github.ref_name }}-${{ github.run_id }}", block)
            self.assertIn("stock-intel-rss-${{ github.ref_name }}-", block)

    def test_government_rss_live_smoke_is_manual_and_keeps_its_report(self):
        source = (WORKFLOWS / "government-rss-live-smoke.yml").read_text(encoding="utf-8")
        triggers = source.split("permissions:", 1)[0]
        self.assertIn("workflow_dispatch:", triggers)
        self.assertNotIn("pull_request:", triggers)
        self.assertIn('"mode": "read_only_public_feed_smoke"', source)
        self.assertIn("government-rss-live-smoke.json", source)

    def test_central_offline_ci_is_pr_required_and_does_not_ignore_failures(self):
        source = (WORKFLOWS / "stock-intel-ci.yml").read_text(encoding="utf-8")
        self.assertIn("pull_request:", source)
        self.assertIn("python -m unittest discover -s tests -v", source)
        self.assertIn("node tests/apps_script_runtime_regression.js", source)
        self.assertIn("contents: read", source)
        self.assertNotIn("continue-on-error:", source)


if __name__ == "__main__":
    unittest.main()
