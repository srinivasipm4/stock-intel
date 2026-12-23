import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests

MODEL = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
URL = "https://integrate.api.nvidia.com/v1/chat/completions"

PROMPT = """You are an Indian equity research analyst.

Analyse this hypothetical company news:
ABC Ltd has received an order worth INR 850 crore.
Previous financial year revenue: INR 2,000 crore.
Order execution period: 24 months.

Calculate:
1. Order value as a percentage of annual revenue.
2. Average monthly order execution value.
3. Average quarterly execution value, assuming eight equal quarters.

Rules:
- Do not invent information.
- Treat equal execution across 24 months as an assumption.
- Keep assumptions and risks concise (maximum 2 items each).
- Keep summary to one short sentence.
- Return strictly valid JSON only, with no Markdown or code fences.
- Numeric fields must be numbers.

Return exactly this structure:
{
  "event_type": "",
  "sentiment": "",
  "order_value_crore": 0,
  "order_percentage_of_annual_revenue": 0,
  "monthly_execution_crore": 0,
  "quarterly_execution_crore": 0,
  "assumptions": [],
  "risks": [],
  "summary": ""
}"""

def main():
    api_key = os.environ.get("NVIDIA_API_KEY")
    if not api_key:
        raise RuntimeError("NVIDIA_API_KEY secret is missing.")

    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": PROMPT}],
        "temperature": 0.2,
        "top_p": 0.7,
        "max_tokens": 2048,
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
                        content = delta.get("content")
                        if content:
                            if first_token_seconds is None:
                                first_token_seconds = time.perf_counter() - started
                            chunks.append(content)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"

    elapsed = time.perf_counter() - started
    text = "".join(chunks).strip()
    parsed = None
    json_valid = False
    parse_error = None
    if text:
        candidate = text
        if candidate.startswith("```"):
            candidate = re.sub(r"^\`\`\`(?:json)?\\s*|\\s*\`\`\`$", "", candidate, flags=re.IGNORECASE)
        try:
            parsed = json.loads(candidate)
            json_valid = isinstance(parsed, dict)
            if not json_valid:
                parse_error = "Response JSON is not an object."
        except json.JSONDecodeError as exc:
            parse_error = str(exc)

    required_keys = {
        "event_type", "sentiment", "order_value_crore",
        "order_percentage_of_annual_revenue", "monthly_execution_crore",
        "quarterly_execution_crore", "assumptions", "risks", "summary"
    }
    schema_valid = isinstance(parsed, dict) and required_keys.issubset(parsed.keys())
    numeric_keys = [
        "order_value_crore", "order_percentage_of_annual_revenue",
        "monthly_execution_crore", "quarterly_execution_crore"
    ]
    numeric_valid = schema_valid and all(
        isinstance(parsed.get(key), (int, float)) and not isinstance(parsed.get(key), bool)
        for key in numeric_keys
    )
    completion_tokens = (usage or {}).get("completion_tokens")
    tps = None
    if completion_tokens and first_token_seconds is not None and elapsed > first_token_seconds:
        tps = round(completion_tokens / (elapsed - first_token_seconds), 2)

    result = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "provider": "NVIDIA NIM",
        "model": MODEL,
        "http_status": status_code,
        "success": status_code == 200 and json_valid and schema_valid and numeric_valid,
        "finish_reason": finish_reason,
        "schema_valid": schema_valid,
        "numeric_fields_valid": numeric_valid,
        "response_seconds": round(elapsed, 2),
        "time_to_first_token_seconds": round(first_token_seconds, 2) if first_token_seconds is not None else None,
        "completion_tokens_per_second": tps,
        "usage": usage,
        "json_valid": json_valid,
        "parse_error": parse_error,
        "error": error,
        "response_text": text,
        "parsed_response": parsed,
    }

    with open("nvidia_nemotron_test_result.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"Model: {MODEL}")
    print(f"HTTP status: {status_code}")
    print(f"Response time: {elapsed:.2f}s")
    print(f"TTFT: {result['time_to_first_token_seconds']}s")
    print(f"Completion TPS: {tps}")
    print(f"Finish reason: {finish_reason}")
    print(f"JSON valid: {json_valid}")
    print(f"Schema valid: {schema_valid}")
    print(f"Numeric fields valid: {numeric_valid}")
    if usage:
        print(f"Token usage: {json.dumps(usage)}")
    if error:
        print(f"Error: {error}")
    if parse_error:
        print(f"JSON parse error: {parse_error}")
    print("Full response:")
    print(text or "(No response text)")
    if error or not result["success"]:
        sys.exit(1)

if __name__ == "__main__":
    main()
