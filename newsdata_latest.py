"""NewsData.io latest/breaking Indian business-news adapter.

This adapter is called only by the scheduled MainWatchlist daily news scan.
It uses the v1 Latest endpoint (not the general historical News endpoint),
paginates up to a strict per-run credit budget, never retries, and returns normalized records
for the existing deterministic stock/sector relevance pipeline.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

NEWSDATA_LATEST_URL = "https://newsdata.io/api/1/latest"
IST = ZoneInfo("Asia/Kolkata")
MAX_RESULTS_FREE = 10
MAX_REQUESTS_PER_RUN = 20  # 20 credits = up to 200 raw articles; reserve 180 daily credits.
LATEST_WINDOW_HOURS = 48


def _as_values(value: Any) -> set[str]:
    if isinstance(value, (list, tuple, set)):
        values = value
    elif value is None:
        values = []
    else:
        values = [value]
    return {str(item).strip().casefold() for item in values if str(item).strip()}


def _parse_published(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    candidates = [text]
    if text.endswith("Z"):
        candidates.insert(0, text[:-1] + "+00:00")
    for candidate in candidates:
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed.replace(tzinfo=IST) if parsed.tzinfo is None else parsed
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.replace(tzinfo=IST) if parsed.tzinfo is None else parsed
        except ValueError:
            pass
    try:
        parsed = parsedate_to_datetime(text)
        return parsed.replace(tzinfo=IST) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError, OverflowError):
        return None


def _is_india(value: Any) -> bool:
    return bool(_as_values(value) & {"in", "india"})

 
def normalize_latest_business_articles(
    payload: Any,
    *,
    now: datetime | None = None,
    max_age_hours: int = LATEST_WINDOW_HOURS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fail closed on missing/mismatched India, English, business or news tags."""
    if not isinstance(payload, dict) or str(payload.get("status", "")).casefold() != "success":
        raise ValueError("NewsData.io latest response has an invalid status")
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        raise ValueError("NewsData.io latest response results must be a list")

    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    current = current.astimezone(IST)
    counters = {
        "received": len(raw_results),
        "accepted": 0,
        "rejected_metadata": 0,
        "rejected_date": 0,
        "rejected_duplicate": 0,
        "rejected_provider_duplicate": 0,
        "rejected_irrelevant_tag": 0,
        "rejected_invalid": 0,
        "date_samples": [],
    }
    accepted: list[dict[str, Any]] = []
    seen = set()

    for raw in raw_results[:MAX_RESULTS_FREE]:
        if not isinstance(raw, dict):
            counters["rejected_invalid"] += 1
            continue
        title = str(raw.get("title") or "").strip()
        link = str(raw.get("link") or raw.get("url") or "").strip()
        parsed_url = urlparse(link)
        if not title or parsed_url.scheme != "https" or not parsed_url.netloc:
            counters["rejected_invalid"] += 1
            continue

        provider_duplicate = (
            raw.get("duplicate") is True
            or str(raw.get("duplicate") or "").strip().casefold() in {"true", "1", "yes"}
        )
        if provider_duplicate:
            counters["rejected_provider_duplicate"] += 1
            continue

        raw_ai_tags = raw.get("ai_tag") or raw.get("ai_tags") or []
        ai_tags = _as_values(raw_ai_tags)
        non_market_tags = {
            "movies", "sports", "entertainment", "celebrity", "music",
            "television", "gaming"
        }
        if ai_tags & non_market_tags:
            counters["rejected_irrelevant_tag"] += 1
            continue

        country = raw.get("country")
        language = raw.get("language")
        category = raw.get("category")
        datatype = raw.get("datatype")
        if (
            not _is_india(country)
            or not (_as_values(language) & {"en", "english"})
            or "business" not in _as_values(category)
            or "news" not in _as_values(datatype)
        ):
            counters["rejected_metadata"] += 1
            continue

        # In the v1 response pubDateTZ is the timezone label (e.g.
        # "Asia/Kolkata"), not a timestamp. pubDate contains the date/time.
        published_text = str(
            raw.get("pubDate") or raw.get("published_at") or ""
        ).strip()
        published_dt = _parse_published(published_text)
        if published_dt is None:
            counters["rejected_date"] += 1
            if len(counters["date_samples"]) < 5:
                counters["date_samples"].append({
                    "pubDateTZ": str(raw.get("pubDateTZ") or "")[:100],
                    "pubDate": str(raw.get("pubDate") or "")[:100],
                    "reason": "unparseable",
                })
            continue
        age = current - published_dt.astimezone(IST)
        if age < timedelta(0) or age > timedelta(hours=max_age_hours):
            counters["rejected_date"] += 1
            if len(counters["date_samples"]) < 5:
                counters["date_samples"].append({
                    "published": published_text[:100],
                    "age_hours": round(age.total_seconds() / 3600, 2),
                    "reason": "future" if age < timedelta(0) else "older_than_48h",
                })
            continue

        article_id = str(raw.get("article_id") or raw.get("id") or "").strip()
        dedupe_key = article_id or link.split("#", 1)[0].rstrip("/").casefold()
        if dedupe_key in seen:
            counters["rejected_duplicate"] += 1
            continue
        seen.add(dedupe_key)

        source = str(raw.get("source_name") or raw.get("source_id") or "NewsData.io").strip()
        ai_tags = raw.get("ai_tag") or raw.get("ai_tags") or []
        if not isinstance(ai_tags, list):
            ai_tags = [ai_tags]
        accepted.append({
            "title": title[:500],
            "link": link[:2048],
            "source": source[:160],
            "published": published_text[:100],
            "description": str(raw.get("description") or raw.get("content") or "")[:3000],
            "provider": "NewsData.io",
            "provider_article_id": article_id[:200],
            "country": sorted(_as_values(country)),
            "language": sorted(_as_values(language)),
            "category": sorted(_as_values(category)),
            "datatype": sorted(_as_values(datatype)),
            "ai_tag": sorted(_as_values(ai_tags)),
            "sentiment": str(raw.get("sentiment") or "").strip().casefold(),
            "duplicate": bool(raw.get("duplicate", False)),
            "breaking_news": True,
        })

    counters["accepted"] = len(accepted)
    return accepted, counters


def fetch_latest_business_news(
    api_key: str,
    *,
    session=None,
    now: datetime | None = None,
    max_requests: int = MAX_REQUESTS_PER_RUN,
) -> dict[str, Any]:
    """Fetch paginated latest Indian English business news within a strict credit budget.

    The free tier permits 10 articles per request. Each page costs one credit;
    pagination is bounded by max_requests and never retries a failed page.
    """
    key = str(api_key or "").strip()
    if not key:
        return {
            "request_status": "skipped_no_api_key",
            "coverage_status": "not_checked",
            "request_count": 0,
            "articles": [],
            "counters": {},
        }

    request_limit = max(1, min(int(max_requests), MAX_REQUESTS_PER_RUN))
    params = {
        "category": "business",
        "country": "in",
        "language": "en",
        "datatype": "news",
        "timezone": "Asia/Kolkata",
        "size": MAX_RESULTS_FREE,
    }
    active_session = session or requests.Session()
    accepted: list[dict[str, Any]] = []
    seen_articles: set[str] = set()
    seen_pages: set[str] = set()
    aggregate = {
        "received": 0,
        "accepted": 0,
        "rejected_metadata": 0,
        "rejected_date": 0,
        "rejected_duplicate": 0,
        "rejected_provider_duplicate": 0,
        "rejected_irrelevant_tag": 0,
        "rejected_invalid": 0,
        "date_samples": [],
    }
    request_count = 0
    provider_total_results = 0
    page_token: str | None = None
    stop_reason = "no_more_pages"
    last_http_status: int | None = None
    error_code: str | None = None
    error_message: str | None = None

    while request_count < request_limit:
        page_params = dict(params)
        if page_token:
            page_params["page"] = page_token
        try:
            response = active_session.get(
                NEWSDATA_LATEST_URL,
                params=page_params,
                headers={
                    "X-ACCESS-KEY": key,
                    "User-Agent": "IndianStockIntelligence/1.0 (daily breaking business news)",
                },
                timeout=25,
            )
        except requests.RequestException as error:
            request_count += 1
            stop_reason = "transport_error_no_retry"
            error_message = str(error)[:240]
            break

        request_count += 1
        last_http_status = response.status_code
        try:
            payload = response.json()
        except ValueError:
            payload = {}

        if response.status_code != 200:
            details = payload.get("results") if isinstance(payload, dict) else {}
            if isinstance(details, list):
                details = next((item for item in details if isinstance(item, dict)), {})
            if not isinstance(details, dict):
                details = {}
            error_code = (
                (payload.get("code") if isinstance(payload, dict) else None)
                or details.get("code")
            )
            error_message = str(
                (payload.get("message") if isinstance(payload, dict) else None)
                or details.get("message")
                or getattr(response, "text", "")[:240]
            )[:240]
            stop_reason = "rate_limited_no_retry" if response.status_code == 429 else "http_error_no_retry"
            break

        if not isinstance(payload, dict) or str(payload.get("status", "")).casefold() != "success":
            stop_reason = "invalid_response_no_retry"
            error_message = "NewsData.io returned a non-success response"
            break

        if request_count == 1:
            try:
                provider_total_results = int(payload.get("totalResults", payload.get("total_results", 0)) or 0)
            except (TypeError, ValueError):
                provider_total_results = 0

        try:
            page_articles, page_counts = normalize_latest_business_articles(payload, now=now)
        except (TypeError, ValueError) as error:
            stop_reason = "invalid_page_payload_no_retry"
            error_message = str(error)[:240]
            break
        for key_name in aggregate:
            if key_name == "date_samples":
                remaining = max(0, 5 - len(aggregate["date_samples"]))
                aggregate["date_samples"].extend(page_counts.get("date_samples", [])[:remaining])
            else:
                aggregate[key_name] += int(page_counts.get(key_name, 0) or 0)

        for article in page_articles:
            article_key = (
                str(article.get("provider_article_id") or "").strip()
                or str(article.get("link") or "").split("#", 1)[0].rstrip("/").casefold()
            )
            if article_key in seen_articles:
                aggregate["rejected_duplicate"] += 1
                continue
            seen_articles.add(article_key)
            accepted.append(article)

        next_token = payload.get("nextPage") or payload.get("next_page")
        if not next_token:
            stop_reason = "no_more_pages"
            break
        next_token = str(next_token).strip()
        if not next_token or next_token in seen_pages or next_token == page_token:
            stop_reason = "repeated_page_token"
            break
        seen_pages.add(next_token)
        page_token = next_token
    else:
        stop_reason = "request_budget_reached"

    aggregate["accepted"] = len(accepted)
    failure_stop_reasons = {
        "transport_error_no_retry", "rate_limited_no_retry",
        "http_error_no_retry", "invalid_response_no_retry",
        "invalid_page_payload_no_retry", "repeated_page_token",
    }
    if request_count == 0:
        request_status = "not_requested"
    elif stop_reason in failure_stop_reasons and accepted:
        request_status = "partial_success"
    elif stop_reason in failure_stop_reasons:
        request_status = "request_failed_no_retry"
    else:
        request_status = "success"

    return {
        "request_status": request_status,
        "coverage_status": "articles_found" if accepted else "no_eligible_articles",
        "request_count": request_count,
        "request_budget": request_limit,
        "credits_used": request_count,
        "max_articles_theoretical": request_count * MAX_RESULTS_FREE,
        "stop_reason": stop_reason,
        "http_status": last_http_status,
        "error_code": error_code,
        "error_message": error_message,
        "total_results": provider_total_results,
        "article_count": len(accepted),
        "counters": aggregate,
        "articles": accepted,
        "sheets_accessed": False,
        "telegram_accessed": False,
    }
