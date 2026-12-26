"""Read-only, Lightning-only NVIDIA NIM diagnostic; no Sheets or Telegram access."""
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
ENDPOINT = "https://integrate.api.nvidia.com/v1/chat/completions"


def main():
    api_key = os.getenv("NVIDIA_NIM_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("NVIDIA_NIM_API_KEY is not configured.")

    prompt = (
        "You are analysing an Indian listed company. In 3 concise bullet points, "
        "explain what information is needed to assess a sharp weekly share-price "
        "decline. Do not invent company-specific facts. Return plain text."
    )
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": 4096,
        "reasoning_budget": 1024
    }
    started = time.monotonic()
    logging.info(
        "NVIDIA_LIGHTNING_DIAGNOSTIC mode=READ_ONLY model=%s sheets=DISABLED telegram=DISABLED",
        MODEL
    )
    response_text = ""
    status = "FAILED"
    error = ""
    http_status = None
    try:
        response = requests.post(
            ENDPOINT,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=90
        )
        http_status = response.status_code
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("NVIDIA Lightning returned no completion choices.")
        message = choices[0].get("message") or {}
        response_text = str(message.get("content") or "").strip()
        if not response_text:
            raise RuntimeError(
                "NVIDIA Lightning returned empty final content "
                f"(finish_reason={choices[0].get('finish_reason')})."
            )
        status = "SUCCESS"
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:1000]}"
        logging.error("NVIDIA_LIGHTNING_ERROR status=%s error=%s", http_status or "unknown", error)

    elapsed = round(time.monotonic() - started, 2)
    logging.info(
        "NVIDIA_LIGHTNING_RESULT status=%s http_status=%s elapsed_s=%s output_chars=%s",
        status, http_status or "unknown", elapsed, len(response_text)
    )
    if response_text:
        logging.info("NVIDIA_LIGHTNING_OUTPUT preview=%s", response_text[:1500])

    report = {
        "run_type": "read_only_nvidia_lightning_only",
        "model": MODEL,
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "http_status": http_status,
        "elapsed_seconds": elapsed,
        "output": response_text[:5000],
        "error": error
    }
    Path("nvidia-lightning-diagnostic.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if status != "SUCCESS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
