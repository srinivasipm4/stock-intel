"""Bounded direct GDELT DOC API adapter used for isolated validation.

The adapter performs at most one request per invocation, keeps the result
count small, and never retries HTTP 429 or any other response. GDELT remains
an optional discovery/corroboration source, not an authority for issuer facts.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import requests

GDELT_DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
MAX_RESULTS = 10
COMPANY_TERMS = (
    "Reliance Industries",
    "Tata Motors",
    "State Bank of India",
)


def build_gdelt_params() -> dict[str, str | int]:
    phrases = " OR ".join(f'"{term}"' for term in COMPANY_TERMS)
    return {
        "query": f"({phrases}) sourcecountry:india",
        "mode": "ArtList",
        "format": "json",
        "maxrecords": MAX_RESULTS,
        "sort": "DateDesc",
        "timespan": "7d",
    }


def normalize_gdelt_payload(payload: Any) -> list[dict[str, str]]:
    if not isinstance(payload, dict):
        raise ValueError("GDELT response must be a JSON object")
    raw_articles = payload.get("articles", [])
    if not isinstance(raw_articles, list):
        raise ValueError("GDELT articles must be a list")

    normalized = []
    for raw in raw_articles[:MAX_RESULTS]:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        url = str(raw.get("url") or "").strip()
        seendate = str(raw.get("seendate") or "").strip()
        if not title or not url.startswith("https://") or not seendate:
            continue
        lowered = title.casefold()
        matched = [
            term for term in COMPANY_TERMS
            if term.casefold() in lowered
        ]
        normalized.append({
            "title": title[:500],
            "url": url[:2048],
            "domain": str(raw.get("domain") or "").strip()[:200],
            "source_country": str(raw.get("sourcecountry") or "").strip(),
            "language": str(raw.get("language") or "").strip(),
            "seen_date": seendate,
            "title_match": "direct" if matched else "context_candidate",
            "matched_company_terms": ", ".join(matched),
        })
    return normalized


def search_gdelt_once(session=None) -> dict[str, Any]:
    session = session or requests.Session()
    params = build_gdelt_params()
    report: dict[str, Any] = {
        "provider": "GDELT DOC 2.0",
        "request_count": 1,
        "retries": 0,
        "max_records": MAX_RESULTS,
        "timespan": "7d",
        "query": params["query"],
        "source_country_filter": "india",
        "status": "failed",
    }
    response = session.get(
        GDELT_DOC_URL,
        params=params,
        headers={"User-Agent": "IndianStockIntelligence/1.0 (read-only news-source test)"},
        timeout=30,
    )
    report["http_status"] = response.status_code
    if response.status_code == 429:
        report["status"] = "rate_limited_no_retry"
        return report
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        report["status"] = "invalid_json"
        report["response_prefix"] = response.text[:160]
        return report
    articles = normalize_gdelt_payload(payload)
    report["status"] = "passed"
    report["article_count"] = len(articles)
    report["direct_title_match_count"] = sum(
        item["title_match"] == "direct" for item in articles
    )
    report["publisher_domains"] = sorted({
        item["domain"] for item in articles if item["domain"]
    })[:10]
    report["articles"] = articles
    report["checked_at"] = datetime.now(timezone.utc).isoformat()
    return report
