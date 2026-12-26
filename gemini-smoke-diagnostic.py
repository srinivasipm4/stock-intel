"""Single-request, read-only Gemini API diagnostic; no Sheets or Telegram access."""
import importlib.util
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from google import genai

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
MODEL = "gemini-3.8-flash"


def load_production_helpers():
    spec = importlib.util.spec_from_file_location("stock_intel", "stock-intel.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main():
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    helpers = load_production_helpers()
    client = genai.Client(
        api_key=api_key,
        http_options=genai.types.HttpOptions(timeout=30000)
    )
    report = {
        "run_type": "read_only_single_gemini_request",
        "model": MODEL,
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "FAILED",
        "http_status": None,
        "response_text": "",
        "structured_error": ""
    }
    try:
        response = client.models.generate_content(
            model=MODEL,
            contents="Reply with exactly: GEMINI_OK"
        )
        text = str(getattr(response, "text", "") or "").strip()
        if not text:
            raise RuntimeError("Gemini returned empty final text.")
        report["status"] = "SUCCESS"
        report["response_text"] = text[:500]
        logging.info("GEMINI_SMOKE_RESULT status=SUCCESS model=%s output_chars=%s", MODEL, len(text))
    except Exception as error:
        status = helpers._get_ai_error_status_code(error)
        details = helpers._safe_gemini_error_details(error)
        report["http_status"] = status
        report["structured_error"] = details
        helpers._record_ai_provider_failure("Gemini", error)
        logging.error("GEMINI_SMOKE_RESULT status=FAILED model=%s http_status=%s exception_type=%s", MODEL, status or "unknown", type(error).__name__)

    Path("gemini-smoke-diagnostic.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if report["status"] != "SUCCESS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
