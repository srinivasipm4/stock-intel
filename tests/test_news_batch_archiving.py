import ast
import math
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo


SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
NODE = next(
    item for item in TREE.body
    if isinstance(item, ast.FunctionDef) and item.name == "record_news_articles_batch"
)


class FakeResponse:
    def __init__(self, submitted):
        self.submitted = submitted

    def raise_for_status(self):
        return None

    def json(self):
        return {
            "success": True,
            "appended": self.submitted,
            "merged": 0,
            "rejected": 0,
        }


class NewsBatchArchivingTests(unittest.TestCase):
    def load_function(self, post_mock):
        namespace = {
            "requests": SimpleNamespace(post=post_mock),
            "ALERT_WEB_APP_URL": "https://apps-script.example/exec",
            "ALERT_API_SECRET": "test-secret",
            "datetime": datetime,
            "IST": ZoneInfo("Asia/Kolkata"),
            "logging": __import__("logging"),
            "math": math,
            "parse_news_datetime": lambda value: datetime.fromisoformat(
                value.replace("Z", "+00:00")
            ),
            "RuntimeError": RuntimeError,
        }
        exec(compile(ast.Module(body=[NODE], type_ignores=[]), "stock-intel.py", "exec"), namespace)
        return namespace["record_news_articles_batch"]

    def test_splits_205_articles_into_bounded_batches(self):
        def post_side_effect(url, *, json, timeout, allow_redirects):
            return FakeResponse(len(json["articles"]))

        post = Mock(side_effect=post_side_effect)
        save = self.load_function(post)
        rows = [
            {
                "title": f"Business update {i}",
                "link": f"https://publisher.example/{i}",
                "source": "Publisher",
                "published": "2026-12-30T12:00:00+05:30",
                "matched_stock_codes": "NSE:TEST",
                "matched_stock_names": "Test Limited",
                "relevance_score": 70,
                "alert_status": "MATCHED",
            }
            for i in range(205)
        ]

        result = save(rows, chunk_size=100)

        self.assertEqual(post.call_count, 3)
        self.assertEqual(
            [len(call.kwargs["json"]["articles"]) for call in post.call_args_list],
            [100, 100, 5],
        )
        self.assertTrue(all(
            call.kwargs["json"]["type"] == "news_batch"
            for call in post.call_args_list
        ))
        self.assertEqual(result["submitted"], 205)
        self.assertEqual(result["appended"], 205)
        self.assertEqual(result["rejected"], 0)

    def test_skips_invalid_rows_before_calling_apps_script(self):
        post = Mock(return_value=FakeResponse(1))
        save = self.load_function(post)
        rows = [
            {
                "title": "Valid news",
                "link": "https://publisher.example/valid",
                "source": "Publisher",
                "published": "2026-12-30T12:00:00+05:30",
            },
            {
                "title": "Missing source",
                "link": "https://publisher.example/invalid",
                "published": "2026-12-30T12:00:00+05:30",
            },
        ]

        result = save(rows)

        self.assertEqual(post.call_count, 1)
        sent = post.call_args.kwargs["json"]["articles"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["headline"], "Valid news")
        self.assertEqual(result["submitted"], 1)
        self.assertEqual(result["rejected"], 1)
        self.assertFalse(result["success"])

    def test_returns_success_without_network_for_empty_input(self):
        post = Mock()
        save = self.load_function(post)
        result = save([])
        post.assert_not_called()
        self.assertTrue(result["success"])
        self.assertEqual(result["submitted"], 0)
        self.assertEqual(result["rejected"], 0)

    def test_raises_on_apps_script_rejection(self):
        rejected = Mock()
        rejected.raise_for_status.return_value = None
        rejected.json.return_value = {"success": False, "error": "bad batch"}
        post = Mock(return_value=rejected)
        save = self.load_function(post)
        row = {
            "title": "Update",
            "link": "https://publisher.example/update",
            "source": "Publisher",
            "published": "2026-12-30T12:00:00+05:30",
        }
        with self.assertRaises(RuntimeError):
            save([row])


if __name__ == "__main__":
    unittest.main()
