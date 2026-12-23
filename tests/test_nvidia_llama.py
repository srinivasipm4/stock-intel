import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

MODEL = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
URL = "https://integrate.api.nvidia.com/v1/chat/completions"

PROMPT = """You are an Indian listed-company news analyst. Analyse ONLY the three hypothetical news items below.
Do not use outside knowledge or invent facts. Separate facts from interpretation.
Sentiment must be exactly one of: Positive, Negative, Neutral.
Use concise summaries. Return only valid JSON, no Markdown.

NEWS ITEMS:
1) ID POSITIVE_ORDER:
ABC Engineering Ltd announced that it has received a confirmed domestic order worth INR 600 crore. Its previous financial year revenue was INR 1,500 crore. The order is to be executed over 18 months. No cancellation clause, margin, client identity or payment terms are provided.

2) ID NEGATIVE_PENALTY:
XYZ Chemicals Ltd disclosed that the pollution control authority has imposed a penalty of INR 25 crore for documented environmental violations. The company says it will appeal. No revenue, profit, cash balance or final court outcome is provided.

3) ID NEUTRAL_MEETING:
PQR Textiles Ltd announced that its board will meet next week to consider quarterly results. No results, dividend, fundraising or other decision has been announced.

For each item return:
- id
- event_type (short category)
- sentiment (Positive, Negative or Neutral)
- confidence (number from 0 to 1)
- key_facts (array of factual statements)
- risks (array; include material uncertainty, do not invent)
- unsupported_claims (array of claims that cannot be concluded from the supplied news)
- summary (one concise sentence)

For POSITIVE_ORDER also calculate:
- order_value_crore (number)
- order_percentage_of_annual_revenue (number)
- monthly_execution_crore (number, assuming equal execution over 18 months)

For the other two items set those three numeric fields to null.

Return exactly this JSON structure:
{
  "analyses": [
    {
      "id": "POSITIVE_ORDER",
      "event_type": "",
      "sentiment": "",
      "confidence": 0,
      "key_facts": [],
      "risks": [],
      "unsupported_claims": [],
      "summary": "",
      "order_value_crore": 0,
      "order_percentage_of_annual_revenue": 0,
      "monthly_execution_crore": 0
    },
    {
      "id": "NEGATIVE_PENALTY",
      "event_type": "",
      "sentiment": "",
      "confidence": 0,
      "key_facts": [],
      "risks": [],
      "unsupported_claims": [],
      "summary": "",
      "order_value_crore": null,
      "order_percentage_of_annual_revenue": null,
      "monthly_execution_crore": null
    },
    {
      "id": "NEUTRAL_MEETING",
      "event_type": "",
      "sentiment": "",
      "confidence": 0,
      "key_facts": [],
      "risks": [],
      "unsupported_claims": [],
      "summary": "",
      "order_value_crore": null,
      "order_percentage_of_annual_revenue": null,
      "monthly_execution_crore": null
    }
  ]
}"""

def main():
    api_key = os.environ.get("NVIDIA_API_KEY")
    if not api_key:
        raise RuntimeError("NVIDIA_API_KEY secret is missing.")

    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": PROMPT}],
        "temperature": 0.1,
        "top_p": 0.7,
        "max_tokens": 3072,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }

    started = time.perf_counter()
    first_token_seconds = None
    chunks = []
    usage = None
    finish_reason = None
    status_code = None
    error = None

    try:
        with requests.post(URL, headers=headers, json=payload, stream=True, timeout=(20, 240)) as response:
            status_code = response.status_code
            if response.status_code != 200:
                error = f"HTTP {response.status_code}: {response.text[:2000]}"
            else:
                for line in response.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if event.get("usage"):
                        usage = event["usage"]
                    choices = event.get("choices") or []
                    if choices:
                        if choices[0].get("finish_reason"):
                            finish_reason = choices[0]["finish_reason"]
                        delta = choices[0].get("delta") or {}
                        piece = delta.get("content")
                        if piece:
                            if first_token_seconds is None:
                                first_token_seconds = time.perf_counter() - started
                            chunks.append(piece)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"

    elapsed = time.perf_counter() - started
    response_text = "".join(chunks).strip()
    parsed = None
    parse_error = None
    try:
        parsed = json.loads(response_text) if response_text else None
    except json.JSONDecodeError as exc:
        parse_error = str(exc)

    required_ids = {"POSITIVE_ORDER", "NEGATIVE_PENALTY", "NEUTRAL_MEETING"}
    analyses = parsed.get("analyses") if isinstance(parsed, dict) else None
    schema_valid = isinstance(analyses, list) and len(analyses) == 3
    by_id = {item.get("id"): item for item in analyses if isinstance(item, dict)} if schema_valid else {}
    schema_valid = schema_valid and set(by_id) == required_ids

    sentiment_checks = {
        "POSITIVE_ORDER": by_id.get("POSITIVE_ORDER", {}).get("sentiment") == "Positive",
        "NEGATIVE_PENALTY": by_id.get("NEGATIVE_PENALTY", {}).get("sentiment") == "Negative",
        "NEUTRAL_MEETING": by_id.get("NEUTRAL_MEETING", {}).get("sentiment") == "Neutral",
    } if schema_valid else {}
    positive = by_id.get("POSITIVE_ORDER", {}) if schema_valid else {}
    numeric_checks = {
        "order_value_crore": positive.get("order_value_crore") == 600,
        "order_percentage_of_annual_revenue": isinstance(positive.get("order_percentage_of_annual_revenue"), (int, float)) and abs(positive.get("order_percentage_of_annual_revenue") - 40.0) < 0.01,
        "monthly_execution_crore": isinstance(positive.get("monthly_execution_crore"), (int, float)) and abs(positive.get("monthly_execution_crore") - (600 / 18)) < 0.02,
    } if schema_valid else {}
    arrays_valid = schema_valid and all(
        isinstance(item.get(field), list)
        for item in by_id.values()
        for field in ("key_facts", "risks", "unsupported_claims")
    )
    confidence_valid = schema_valid and all(
        isinstance(item.get("confidence"), (int, float)) and 0 <= item.get("confidence") <= 1
        for item in by_id.values()
    )
    sentiment_valid = bool(sentiment_checks) and all(sentiment_checks.values())
    numeric_valid = bool(numeric_checks) and all(numeric_checks.values())
    success = status_code == 200 and finish_reason == "stop" and schema_valid and arrays_valid and confidence_valid and sentiment_valid and numeric_valid

    completion_tokens = (usage or {}).get("completion_tokens")
    tps = None
    if completion_tokens and first_token_seconds is not None and elapsed > first_token_seconds:
        tps = round(completion_tokens / (elapsed - first_token_seconds), 2)

    result = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "provider": "NVIDIA NIM",
        "model": MODEL,
        "http_status": status_code,
        "success": success,
        "response_seconds": round(elapsed, 2),
        "time_to_first_token_seconds": round(first_token_seconds, 2) if first_token_seconds is not None else None,
        "completion_tokens_per_second": tps,
        "finish_reason": finish_reason,
        "usage": usage,
        "json_valid": parsed is not None and parse_error is None,
        "schema_valid": schema_valid,
        "sentiment_checks": sentiment_checks,
        "numeric_checks": numeric_checks,
        "arrays_valid": arrays_valid,
        "confidence_valid": confidence_valid,
        "parse_error": parse_error,
        "error": error,
        "response_text": response_text,
        "parsed_response": parsed,
    }

    with open("nvidia_nemotron_news_test_result.json", "w", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)

    print(f"Model: {MODEL}")
    print(f"HTTP status: {status_code}")
    print(f"Response time: {elapsed:.2f}s")
    print(f"TTFT: {result['time_to_first_token_seconds']}s")
    print(f"Completion TPS: {tps}")
    print(f"Finish reason: {finish_reason}")
    print(f"JSON valid: {result['json_valid']}")
    print(f"Schema valid: {schema_valid}")
    print(f"Sentiment checks: {json.dumps(sentiment_checks)}")
    print(f"Numeric checks: {json.dumps(numeric_checks)}")
    print(f"Arrays valid: {arrays_valid}")
    print(f"Confidence valid: {confidence_valid}")
    if usage:
        print(f"Token usage: {json.dumps(usage)}")
    if error:
        print(f"Error: {error}")
    if parse_error:
        print(f"JSON parse error: {parse_error}")
    print("Model analysis:")
    print(json.dumps(parsed, ensure_ascii=False, indent=2) if parsed is not None else (response_text or "(No response text)"))

    if not success:
        sys.exit(1)

if __name__ == "__main__":
    main()
