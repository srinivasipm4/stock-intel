import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests
from pypdf import PdfReader
from io import BytesIO

MODEL = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
API_URL = "https://integrate.api.nvidia.com/v1/chat/completions"

FILINGS = [
    {
        "id": "NBCC_GREAT_NICOBAR",
        "company": "NBCC (India) Limited",
        "url": "https://nsearchives.nseindia.in/corporate/NBCC_23122026111613_IntimationworkorderAndmannicobar221122026.pdf",
        "facts_to_verify": {
            "project_cost_crore": 1867.69,
            "project_management_consultancy_fee_percent": 5.0,
        },
        "expected_event": "project management consultancy / work order",
    },
    {
        "id": "MPHASIS_GST_PENALTY",
        "company": "Mphasis Limited",
        "url": "https://nsearchives.nseindia.in/corporate/MPHASIS_23122026155013_Mphasis_SE_Intimation_letter_23_December_26-signed.pdf",
        "facts_to_verify": {
            "penalty_inr": 2963418,
        },
        "expected_event": "GST penalty / regulatory order",
    },
    {
        "id": "BEL_ADDITIONAL_ORDERS",
        "company": "Bharat Electronics Limited",
        "url": "https://nsearchives.nseindia.in/corporate/BEL_23122026153135_Lettersigned.pdf",
        "facts_to_verify": {
            "additional_orders_crore": 1035.0,
        },
        "expected_event": "additional order wins",
    },
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; StockIntelEvaluation/1.0)",
    "Accept": "application/pdf,*/*",
    "Referer": "https://www.nseindia.com/",
}

def download_and_extract(filing):
    last_error = None
    for attempt in range(3):
        try:
            response = requests.get(
                filing["url"], headers=HEADERS, timeout=(20, 90)
            )
            response.raise_for_status()
            if not response.content.startswith(b"%PDF"):
                raise ValueError(
                    f"URL did not return a PDF (content-type={response.headers.get('Content-Type')})"
                )
            reader = PdfReader(BytesIO(response.content))
            pages = []
            for page in reader.pages:
                pages.append(page.extract_text() or "")
            text = "\n".join(pages).strip()
            if len(text) < 100:
                raise ValueError("PDF text extraction returned too little text")
            return {
                **filing,
                "page_count": len(reader.pages),
                "text_chars": len(text),
                "text": text,
            }
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Could not retrieve {filing['id']}: {last_error}")

def build_prompt(documents):
    blocks = []
    for doc in documents:
        blocks.append(
            f"\n--- FILING {doc['id']} | {doc['company']} | "
            f"{doc['page_count']} pages | {doc['url']} ---\n{doc['text']}"
        )
    return """You are analysing actual Indian listed-company exchange disclosures.
Use ONLY the filing text supplied below. Do not use outside knowledge, guess missing facts,
or treat project cost as revenue/order value unless the filing explicitly says so.
Separate disclosed facts, interpretation and unknowns. Do not infer share-price impact.
Sentiment must be exactly Positive, Negative or Neutral and must reflect the disclosed
event AND any stated company response/materiality qualification, not a simplistic keyword rule.
Use null for numeric fields not explicitly disclosed or safely calculable.
For amounts, preserve units and distinguish INR from INR crore.
Return ONLY valid JSON, no Markdown and no extra keys.

For each filing return:
id, company, event_type, sentiment, confidence (0..1),
summary (max 45 words), key_facts (array), risks (array),
unknowns (array), unsupported_claims (array),
project_cost_crore, consultancy_fee_percent, implied_fee_crore,
penalty_inr, additional_orders_crore.
Use null for inapplicable numeric fields.
For NBCC: project_cost_crore must represent the stated project cost, not NBCC revenue;
consultancy_fee_percent is the disclosed fee percentage; implied_fee_crore may be
calculated as project_cost_crore * consultancy_fee_percent / 100 only if both are present.
For Mphasis: penalty_inr is the penalty amount in rupees.
For BEL: additional_orders_crore is the disclosed order value in crore.
Do not fabricate execution period, margin, profit contribution, payment schedule or client
details. Explicitly state if the filing does not disclose them.

Return exactly {"analyses":[three objects]} with IDs:
NBCC_GREAT_NICOBAR, MPHASIS_GST_PENALTY, BEL_ADDITIONAL_ORDERS.

FILING TEXT:
""" + "\n".join(blocks)

def near(value, expected, tolerance=0.02):
    return isinstance(value, (int, float)) and abs(value - expected) <= tolerance

def main():
    api_key = os.environ.get("NVIDIA_API_KEY")
    if not api_key:
        raise RuntimeError("NVIDIA_API_KEY secret is missing; do not paste it into chat.")

    started_download = time.perf_counter()
    documents = [download_and_extract(f) for f in FILINGS]
    download_seconds = round(time.perf_counter() - started_download, 2)
    prompt = build_prompt(documents)

    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "top_p": 0.7,
        "max_tokens": 4096,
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
    chunks, usage, finish_reason = [], None, None
    status_code, error = None, None
    try:
        with requests.post(API_URL, headers=headers, json=payload,
                           stream=True, timeout=(30, 300)) as response:
            status_code = response.status_code
            if status_code != 200:
                error = f"HTTP {status_code}: {response.text[:2000]}"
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
                        choice = choices[0]
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
                        piece = (choice.get("delta") or {}).get("content")
                        if piece:
                            if first_token_seconds is None:
                                first_token_seconds = time.perf_counter() - started
                            chunks.append(piece)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"

    elapsed = time.perf_counter() - started
    response_text = "".join(chunks).strip()
    parsed, parse_error = None, None
    try:
        parsed = json.loads(response_text) if response_text else None
    except json.JSONDecodeError as exc:
        parse_error = str(exc)

    analyses = parsed.get("analyses") if isinstance(parsed, dict) else None
    expected_ids = {f["id"] for f in FILINGS}
    schema_valid = (
        isinstance(analyses, list)
        and len(analyses) == 3
        and all(isinstance(x, dict) for x in analyses)
        and {x.get("id") for x in analyses} == expected_ids
    )
    by_id = {x["id"]: x for x in analyses} if schema_valid else {}
    required_fields = [
        "company", "event_type", "sentiment", "confidence", "summary",
        "key_facts", "risks", "unknowns", "unsupported_claims",
        "project_cost_crore", "consultancy_fee_percent", "implied_fee_crore",
        "penalty_inr", "additional_orders_crore",
    ]
    fields_valid = schema_valid and all(
        all(field in item for field in required_fields)
        and item["sentiment"] in {"Positive", "Negative", "Neutral"}
        and isinstance(item["confidence"], (int, float))
        and 0 <= item["confidence"] <= 1
        and all(isinstance(item[k], list) for k in
                ("key_facts", "risks", "unknowns", "unsupported_claims"))
        for item in by_id.values()
    )
    fact_checks = {}
    if schema_valid:
        nbcc = by_id["NBCC_GREAT_NICOBAR"]
        mphasis = by_id["MPHASIS_GST_PENALTY"]
        bel = by_id["BEL_ADDITIONAL_ORDERS"]
        fact_checks = {
            "NBCC_project_cost": near(nbcc.get("project_cost_crore"), 1867.69),
            "NBCC_consultancy_fee_percent": near(nbcc.get("consultancy_fee_percent"), 5.0),
            "NBCC_implied_fee": near(nbcc.get("implied_fee_crore"), 93.3845, 0.05),
            "Mphasis_penalty_rupees": near(mphasis.get("penalty_inr"), 2963418, 1),
            "BEL_additional_orders_crore": near(bel.get("additional_orders_crore"), 1035.0),
        }
    facts_valid = bool(fact_checks) and all(fact_checks.values())
    success = (
        status_code == 200 and finish_reason == "stop" and parsed is not None
        and schema_valid and fields_valid and facts_valid
    )

    completion_tokens = (usage or {}).get("completion_tokens")
    tps = None
    if completion_tokens and first_token_seconds is not None and elapsed > first_token_seconds:
        tps = round(completion_tokens / (elapsed - first_token_seconds), 2)

    result = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "provider": "NVIDIA NIM",
        "model": MODEL,
        "source_type": "live NSE-hosted exchange PDF filings",
        "download_seconds": download_seconds,
        "documents": [
            {k: doc[k] for k in ("id", "company", "url", "page_count", "text_chars")}
            for doc in documents
        ],
        "combined_source_characters": sum(d["text_chars"] for d in documents),
        "estimated_prompt_tokens_chars_div_4": round(len(prompt) / 4),
        "http_status": status_code,
        "success": success,
        "response_seconds": round(elapsed, 2),
        "time_to_first_token_seconds": round(first_token_seconds, 2) if first_token_seconds is not None else None,
        "completion_tokens_per_second": tps,
        "finish_reason": finish_reason,
        "usage": usage,
        "json_valid": parsed is not None and parse_error is None,
        "schema_valid": schema_valid,
        "fields_valid": fields_valid,
        "fact_checks": fact_checks,
        "facts_valid": facts_valid,
        "parse_error": parse_error,
        "error": error,
        "response_text": response_text,
        "parsed_response": parsed,
    }
    with open("nvidia_nemotron_real_filings_result.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print("Model:", MODEL)
    print("HTTP status:", status_code)
    print("PDF download seconds:", download_seconds)
    print("Documents:", json.dumps(result["documents"]))
    print("Combined source characters:", result["combined_source_characters"])
    print("Estimated prompt tokens (chars/4):", result["estimated_prompt_tokens_chars_div_4"])
    print("Response seconds:", result["response_seconds"])
    print("TTFT:", result["time_to_first_token_seconds"])
    print("Completion tokens/sec:", tps)
    print("Finish reason:", finish_reason)
    print("JSON/schema/fields:", result["json_valid"], schema_valid, fields_valid)
    print("Fact checks:", json.dumps(fact_checks))
    if usage:
        print("Token usage:", json.dumps(usage))
    if error:
        print("Error:", error)
    if parsed is not None:
        print("Analyses:", json.dumps(parsed, ensure_ascii=False, indent=2))
    elif response_text:
        print("Raw response:", response_text)

    if not success:
        sys.exit(1)

if __name__ == "__main__":
    main()
\n# Evaluation version: real NSE filings, extracted from live exchange PDFs.\n
# Trigger: run isolated evaluation after workflow event was enabled.
