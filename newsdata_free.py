"""Bounded NewsData.io free-plan adapter for isolated read-only validation.

Free tier constraints checked against current provider documentation:
- 200 credits/day; one credit per request for news in the recent 30-day window.
- 30 credits per 15 minutes.
- Up to 10 articles/request.
- 12-hour publication delay; last 48 hours accessible on the free plan.
The adapter makes one request per call and never retries. It does not write
Google Sheets or send Telegram messages.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any

import requests

NEWSDATA_URL = "https://newsdata.io/api/2/news"
MAX_QUERY_CHARS = 100
MAX_RESULTS = 10

TEST_COMPANIES = [
    "Reliance Industries",
    "Tata Motors",
    "State Bank of India",
]


def _safe_phrase(value: str) -> str:
    phrase = re.sub(r"[^A-Za-z0-9&.' -]", " ", str(value or ""))
    phrase = re.sub(r"\s+", " ", phrase).strip()
    if len(phrase) < 3:
        raise ValueError("Company phrase is too short")
    return phrase


def build_query_groups(companies: list[str], *, max_chars: int = MAX_QUERY_CHARS) -> list[str]:
    """Pack legal company phrases into free-tier <=100-character OR queries."""
    if max_chars < 10 or max_chars > MAX_QUERY_CHARS:
        raise ValueError("Free-plan query limit must be between 10 and 100 characters")

    groups: list[str] = []
    phrases: list[str] = []
    for raw in companies or []:
        phrase = _safe_phrase(raw)
        candidate = phrases + [phrase]
        query = f'"{phrase}"' if len(candidate) == 1 else "(" + " OR ".join(f'"{item}"' for item in candidate) + ")"
        if len(query) <= max_chars:
            phrases = candidate
            continue
        if not phrases:
            raise ValueError(f"Company phrase cannot fit free-plan query limit: {phrase}")
        groups.append(f'"{phrases[0]}"' if len(phrases) == 1 else "(" + " OR ".join(f'"{item}"' for item in phrases) + ")")
        phrases = [phrase]
        single = f'"{phrase}"'
        if len(single) > max_chars:
            raise ValueError(f"Company phrase cannot fit free-plan query limit: {phrase}")
    if phrases:
        groups.append(f'"{phrases[0]}"' if len(phrases) == 1 else "(" + " OR ".join(f'"{item}"' for item in phrases) + ")")
    return groups


def normalize_newsdata_payload(payload: Any, company_phrases: list[str]) -> list[dict[str, str]]:
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise ValueError("NewsData.io response status is not success")
    raw_articles = payload.get("results") or []
    if not isinstance(raw_articles, list):
        raise ValueError("NewsData.io results must be a list")

    phrases = [_safe_phrase(item) for item in company_phrases]
    articles = []
    for raw in raw_articles[:MAX_RESULTS]:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        url = str(raw.get("link") or "").strip()
        published = str(raw.get("pubDate") or raw.get("pubDateTZ") or "").strip()
        if not title or not url.startswith("https://") or not published:
            continue

        searchable = (title + " " + str(raw.get("description") or "")).casefold()
        matched = [item for item in phrases if item.casefold() in searchable]
        source_name = str(raw.get("source_name") or raw.get("source_id") or "NewsData.io").strip()
        articles.append({
            "title": title[:500],
            "link": url[:2048],
            "source": source_name[:160],
            "published": published[:80],
            "description": str(raw.get("description") or "")[:2000],
            "provider": "NewsData.io",
            "provider_article_id": str(raw.get("article_id") or "")[:200],
            "country": ",".join(raw.get("country") or [])[:80] if isinstance(raw.get("country"), list) else str(raw.get("country") or "")[:80],
            "language": ",".join(raw.get("language") or [])[:80] if isinstance(raw.get("language"), list) else str(raw.get("language") or "")[:80],
            "matched_company_terms": ", ".join(matched),
            "match_type": "direct_candidate" if matched else "context_candidate",
        })
    return articles


def search_newsdata_once(
    company_phrases: list[str] | None = None,
    *,
    session=None,
    api_key: str | None = None,
) -> dict[str, Any]:
    key = (
        api_key if api_key is not None
        else os.environ.get("NEWSDATA_API_KEY")
        or os.environ.get("NEWS_DATA_API_KEY", "")
    ).strip()
    phrases = list(company_phrases or TEST_COMPANIES)
    query_groups = build_query_groups(phrases)

    report: dict[str, Any] = {
        "provider": "NewsData.io",
        "plan_assumption": "free_personal_use",
        "query_groups": query_groups,
        "request_count": 0,
        "retries": 0,
        "max_results": MAX_RESULTS,
        "free_plan_delay_hours": 12,
        "free_plan_daily_credit_limit": 200,
        "status": "skipped_no_api_key",
        "sheets_accessed": False,
        "telegram_accessed": False,
    }
    if not key:
        report["reason"] = "NEWS_DATA_API_KEY is not configured; no request sent."
        return report

    # The free plan only exposes the latest 48-hour window and delays its data.
    params = {
        "q": query_groups[0],
        "country": "in",
        "language": "en",
        "size": MAX_RESULTS,
    }
    active_session = session or requests.Session()
    response = active_session.get(
        NEWSDATA_URL,
        params=params,
        headers={
            "X-ACCESS-KEY": key,
            "User-Agent": "IndianStockIntelligence/1.0 (read-only source validation)",
        },
        timeout=25,
    )
    report["request_count"] = 1
    report["http_status"] = response.status_code
    report["rate_limit_headers"] = {
        "x-ratelimit-limit": response.headers.get("X-RateLimit-Limit"),
        "x-ratelimit-remaining": response.headers.get("X-RateLimit-Remaining"),
        "x-api-limit-remaining": response.headers.get("X-API-Limit-Remaining"),
    }
    if response.status_code == 429:
        report["status"] = "rate_limited_no_retry"
        return report
    if response.status_code != 200:
        try:
            error_payload = response.json()
        except ValueError:
            error_payload = {}
        details = error_payload.get("results") if isinstance(error_payload, dict) else {}
        if isinstance(details, list):
            details = next((item for item in details if isinstance(item, dict)), {})
        if not isinstance(details, dict):
            details = {}
        report["error_code"] = (
            (error_payload.get("code") if isinstance(error_payload, dict) else None)
            or details.get("code")
        )
        report["error_message"] = str(
            (error_payload.get("message") if isinstance(error_payload, dict) else None)
            or details.get("message")
            or response.text[:240]
        )[:240]
        report["status"] = "request_failed_no_retry"
        return report
    try:
        payload = response.json()
    except ValueError:
        report["status"] = "invalid_json"
        return report

    articles = normalize_newsdata_payload(payload, phrases)
    report["total_results"] = int(payload.get("totalResults") or 0)
    report["next_page_available"] = bool(payload.get("nextPage"))
    report["status"] = "passed"
    report["article_count"] = len(articles)
    report["direct_candidate_count"] = sum(
        article["match_type"] == "direct_candidate" for article in articles
    )
    report["publisher_names"] = sorted({
        article["source"] for article in articles if article["source"]
    })[:10]
    report["articles"] = articles
    report["checked_at"] = datetime.now(timezone.utc).isoformat()
    return report
