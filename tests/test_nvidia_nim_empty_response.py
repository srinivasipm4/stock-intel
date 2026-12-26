import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import requests

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
FUNCTIONS = {
    "_call_openai_compatible_provider",
    "_try_nvidia_nim_fallback",
}
nodes = [
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS
]

DISABLED = {}
NAMESPACE = {
    "requests": requests,
    "os": __import__("os"),
    "logging": __import__("logging"),
    "_call_ai_with_retries": lambda provider, fn: fn(),
    "_ai_provider_is_disabled": lambda provider: provider in DISABLED,
    "_disable_ai_provider": lambda provider, reason: DISABLED.setdefault(provider, reason),
    "_call_openai_compatible_provider": None,
}
exec(compile(ast.Module(body=nodes, type_ignores=[]), "stock-intel.py", "exec"), NAMESPACE)


class NvidiaEmptyResponseTests(unittest.TestCase):
    def setUp(self):
        DISABLED.clear()
        __import__("os").environ["NVIDIA_NIM_API_KEY"] = "test-key"
        self.post = Mock()
        NAMESPACE["requests"].post = self.post

    def mock_response(self, payload):
        response = SimpleNamespace(
            json=lambda: payload,
            raise_for_status=lambda: None,
        )
        self.post.return_value = response

    def call_provider(self):
        return NAMESPACE["_call_openai_compatible_provider"](
            "NVIDIA NIM Super VL",
            "https://example.invalid/v1/chat/completions",
            "test-key",
            "test-model",
            "Return a short answer.",
            max_tokens=700,
        )

    def test_extracts_nonempty_final_message_content(self):
        self.mock_response({
            "choices": [{
                "message": {"content": "  Final answer  "},
                "finish_reason": "stop",
            }]
        })
        self.assertEqual(self.call_provider(), "Final answer")

    def test_empty_final_content_does_not_mistake_reasoning_for_answer(self):
        self.mock_response({
            "choices": [{
                "message": {
                    "content": "",
                    "reasoning_content": "long internal reasoning",
                },
                "finish_reason": "length",
            }],
            "usage": {"completion_tokens": 700},
        })
        with self.assertRaisesRegex(
            RuntimeError,
            r"finish_reason=length.*reasoning_content_chars=23.*completion_tokens=700",
        ):
            self.call_provider()

    def test_missing_choices_is_reported_cleanly(self):
        self.mock_response({"id": "response-without-choices"})
        with self.assertRaisesRegex(RuntimeError, "returned no completion choices"):
            self.call_provider()

    def test_empty_content_parts_are_reported_cleanly(self):
        self.mock_response({
            "choices": [{
                "message": {"content": [{"type": "text", "text": ""}]},
                "finish_reason": "stop",
            }]
        })
        with self.assertRaisesRegex(RuntimeError, "returned empty message.content"):
            self.call_provider()

    def test_nvidia_model_with_empty_response_is_disabled_for_rest_of_run(self):
        NAMESPACE["_call_openai_compatible_provider"] = Mock(
            side_effect=RuntimeError(
                "NVIDIA NIM Super VL returned empty message.content "
                "(finish_reason=length, reasoning_content_chars=80, "
                "completion_tokens=700)."
            )
        )
        result = NAMESPACE["_try_nvidia_nim_fallback"]("prompt")
        self.assertIsNone(result)
        self.assertIn("NVIDIA NIM Super VL", DISABLED)
        self.assertIn("NVIDIA NIM Lightning", DISABLED)

    def test_nemotron_requests_use_model_specific_reasoning_and_token_budgets(self):
        provider_call = Mock(
            side_effect=[
                RuntimeError(
                    "NVIDIA NIM Super VL returned empty message.content "
                    "(finish_reason=length, reasoning_content_chars=80, "
                    "completion_tokens=4096)."
                ),
                "Lightning final answer",
            ]
        )
        NAMESPACE["_call_openai_compatible_provider"] = provider_call

        result = NAMESPACE["_try_nvidia_nim_fallback"]("prompt", max_tokens=700)

        self.assertEqual(result, "Lightning final answer")
        self.assertEqual(provider_call.call_count, 2)
        super_call = provider_call.call_args_list[0]
        lightning_call = provider_call.call_args_list[1]
        self.assertEqual(super_call.kwargs["max_tokens"], 4096)
        self.assertEqual(super_call.kwargs["extra_payload"], {"reasoning_effort": "low"})
        self.assertEqual(lightning_call.kwargs["max_tokens"], 4096)
        self.assertEqual(lightning_call.kwargs["extra_payload"], {"reasoning_budget": 1024})

    def test_nvidia_fallback_does_not_return_reasoning_text(self):
        NAMESPACE["_call_openai_compatible_provider"] = Mock(
            side_effect=[
                RuntimeError(
                    "NVIDIA NIM Super VL returned empty message.content "
                    "(finish_reason=length, reasoning_content_chars=80, "
                    "completion_tokens=700)."
                ),
                "Lightning final answer",
            ]
        )
        result = NAMESPACE["_try_nvidia_nim_fallback"]("prompt")
        self.assertEqual(result, "Lightning final answer")
        self.assertIn("NVIDIA NIM Super VL", DISABLED)


if __name__ == "__main__":
    unittest.main()
