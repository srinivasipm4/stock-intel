"""NewsData.io v2 business-news adapter for the MainWatchlist daily scan.

Uses the supported v2 News endpoint with a stable 48-hour accessible-news
window (the Free plan's 12-hour publication delay is accounted for), paginates
within the free-tier credit budget, paces requests, and never retries HTTP 429.
Returns normalized records for the deterministic stock/sector relevance pipeline.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

# API v1 is scheduled to stop working on 2027-11-25. Use the supported v2
# News endpoint, which combines Latest and Archive functionality.
NEWSDATA_NEWS_URL = "https://newsdata.io/api/2/news"
# Backwards-compatible name for the one-request live-probe script and tests.
NEWSDATA_LATEST_URL = NEWSDATA_NEWS_URL
IST = ZoneInfo("Asia/Kolkata")
MAX_RESULTS_FREE = 10
MAX_REQUESTS_PER_RUN = 200
REQUEST_INTERVAL_SECONDS = 32.0  # ~28 requests per rolling 15-minute window.
# 48 hours of accessible news + the Free plan's 12-hour publication delay.
LATEST_WINDOW_HOURS = 60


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

        raw_ai = raw.get("ai") if isinstance(raw.get("ai"), dict) else {}
        raw_ai_tags = raw.get("ai_tag") or raw.get("ai_tags") or raw_ai.get("tag") or []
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

        # v2 returns RFC3339 published_at; retain v1 pubDate compatibility
        # for older cached fixtures and checkpoint records.
        published_text = str(
            raw.get("published_at") or raw.get("pubDate") or ""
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

        raw_source = raw.get("source")
        if isinstance(raw_source, dict):
            source_value = raw_source.get("name") or raw_source.get("url")
        else:
            source_value = raw_source
        source = str(
            raw.get("source_name") or source_value or raw.get("source_id") or "NewsData.io"
        ).strip()
        ai_tags = raw.get("ai_tag") or raw.get("ai_tags") or raw_ai.get("tag") or []
        raw_sentiment = raw.get("sentiment") or raw_ai.get("sentiment") or ""
        if isinstance(raw_sentiment, dict):
            raw_sentiment = raw_sentiment.get("label") or ""
        if not isinstance(ai_tags, list):
            ai_tags = [ai_tags]
        accepted.append({
            "title": title[:500],
            "link": link[:2048],
            "source": source[:160],
            "published": published_text[:100],
            "description": str(
                raw.get("description") or raw.get("meta_description") or raw.get("content") or ""
            )[:3000],
            "provider": "NewsData.io",
            "provider_article_id": article_id[:200],
            "country": sorted(_as_values(country)),
            "language": sorted(_as_values(language)),
            "category": sorted(_as_values(category)),
            "datatype": sorted(_as_values(datatype)),
            "ai_tag": sorted(_as_values(ai_tags)),
            "sentiment": str(raw_sentiment or "").strip().casefold(),
            "duplicate": bool(raw.get("duplicate", False)),
            "breaking_news": True,
        })

    counters["accepted"] = len(accepted)
    return accepted, counters


def _newsdata_v2_from_date(now: datetime | None = None) -> str:
    """Return the stable UTC start of the daily 48-hour accessible-news window."""
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    current_ist = current.astimezone(IST)
    from_date_ist = (
        datetime.combine(
            current_ist.date() - timedelta(days=2),
            datetime.min.time(),
            tzinfo=IST,
        )
        + timedelta(hours=3, minutes=10)
    )
    return from_date_ist.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _checkpoint_today(now: datetime | None = None) -> str:
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    return current.astimezone(IST).strftime("%Y-%m-%d")


def _write_newsdata_checkpoint(path: str | Path, state: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, separators=(",", ":"), default=str),
        encoding="utf-8",
    )
    temporary.replace(target)


def fetch_latest_business_news(
    api_key: str,
    *,
    session=None,
    now: datetime | None = None,
    max_requests: int = MAX_REQUESTS_PER_RUN,
    request_interval_seconds: float = REQUEST_INTERVAL_SECONDS,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
    before_request=None,
    checkpoint_path: str | Path | None = None,
    checkpoint_every_pages: int = 5,
) -> dict[str, Any]:
    """Fetch paginated latest Indian English business news within a daily credit budget.

    Free users receive at most 10 articles per page. Requests are paced at
    32-second intervals, below the published 30-credit/15-minute Free limit.
    The Apps Script reservation callback enforces both the account-wide
    rolling 24-hour budget and rolling 15-minute rate cap before each call.
    Reservations are intentionally not refunded for no-result/error attempts,
    keeping the internal ledger conservative rather than risking a quota overrun.
    Checkpoints allow a same-day rerun to resume from the last saved nextPage.
    """
    key = str(api_key or "").strip()
    today = _checkpoint_today(now)
    if not key:
        return {
            "request_status": "skipped_no_api_key",
            "coverage_status": "not_checked",
            "request_count": 0,
            "credits_used": 0,
            "articles": [],
            "counters": {},
        }

    request_limit = max(1, min(int(max_requests), MAX_REQUESTS_PER_RUN))
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    current_ist = current.astimezone(IST)
    # The MainWatchlist collector normally starts at 15:10 IST. Starting the
    # v2 query at 03:10 IST two days earlier gives 48 hours of articles ending
    # at the Free plan's latest available point (12 hours behind the run).
    # Keeping this start fixed for the IST day also makes checkpoints resumable.
    from_date_ist = (
        datetime.combine(
            current_ist.date() - timedelta(days=2),
            datetime.min.time(),
            tzinfo=IST,
        )
        + timedelta(hours=3, minutes=10)
    )
    from_date = from_date_ist.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    params = {
        "category": "business",
        "country": "in",
        "language": "en",
        "datatype": "news",
        "timezone": "Asia/Kolkata",
        "size": MAX_RESULTS_FREE,
        "sort": "pubdatedesc",
        "remove_duplicate": "1",
        "from_date": from_date,
    }
    query_fingerprint = (
        "v2|business|in|en|news|Asia/Kolkata|size10|"
        "sort:pubdatedesc|dedupe:1|from:" + from_date
    )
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
    request_count_total = 0
    request_count_this_invocation = 0
    provider_total_results = 0
    page_token: str | None = None
    stop_reason = "no_more_pages"
    last_http_status: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    resumed_from_checkpoint = False
    completed_from_checkpoint = False
    pages_since_checkpoint = 0

    if checkpoint_path:
        checkpoint_file = Path(checkpoint_path)
        if checkpoint_file.exists():
            try:
                saved = json.loads(checkpoint_file.read_text(encoding="utf-8"))
                if (
                    isinstance(saved, dict)
                    and saved.get("run_date") == today
                    and saved.get("query_fingerprint") == query_fingerprint
                    and isinstance(saved.get("articles"), list)
                    and (
                        saved.get("status") == "complete"
                        or saved.get("checkpoint_version") == 2
                    )
                ):
                    accepted = [
                        row for row in saved["articles"] if isinstance(row, dict)
                    ]
                    seen_articles = {
                        str(row.get("provider_article_id") or "").strip()
                        or str(row.get("link") or "").split("#", 1)[0].rstrip("/").casefold()
                        for row in accepted
                    }
                    saved_counters = saved.get("counters")
                    if isinstance(saved_counters, dict):
                        for key_name in aggregate:
                            if key_name == "date_samples":
                                aggregate[key_name] = list(saved_counters.get(key_name) or [])[:5]
                            else:
                                aggregate[key_name] = int(saved_counters.get(key_name, 0) or 0)
                    request_count_total = int(saved.get("request_count_total", 0) or 0)
                    provider_total_results = int(saved.get("total_results", 0) or 0)
                    page_token = saved.get("next_page") or None
                    seen_pages = {
                        str(value) for value in (saved.get("seen_pages") or [])
                    }
                    resumed_from_checkpoint = request_count_total > 0
                    completed_from_checkpoint = saved.get("status") == "complete"
                    if saved.get("status") == "rate_limited_no_retry":
                        aggregate["accepted"] = len(accepted)
                        return {
                            "request_status": "partial_success" if accepted else "request_failed_no_retry",
                            "coverage_status": "articles_found" if accepted else "no_eligible_articles",
                            "request_count": request_count_total,
                            "requests_this_invocation": 0,
                            "credits_used": request_count_total,
                            "credits_used_this_invocation": 0,
                            "request_budget": request_limit,
                            "max_articles_theoretical": request_count_total * MAX_RESULTS_FREE,
                            "stop_reason": "rate_limited_no_retry",
                            "http_status": saved.get("http_status") or 429,
                            "error_code": saved.get("error_code"),
                            "error_message": saved.get("error_message") or "NewsData.io was rate-limited earlier today; no same-day retry.",
                            "total_results": provider_total_results,
                            "article_count": len(accepted),
                            "counters": aggregate,
                            "articles": accepted,
                            "resumed_from_checkpoint": True,
                            "checkpoint_status": "rate_limited_no_retry",
                            "sheets_accessed": False,
                            "telegram_accessed": False,
                        }
                    if completed_from_checkpoint:
                        aggregate["accepted"] = len(accepted)
                        return {
                            "request_status": "success",
                            "coverage_status": "articles_found" if accepted else "no_eligible_articles",
                            "request_count": request_count_total,
                            "requests_this_invocation": 0,
                            "credits_used": request_count_total,
                            "credits_used_this_invocation": 0,
                            "request_budget": request_limit,
                            "max_articles_theoretical": request_count_total * MAX_RESULTS_FREE,
                            "stop_reason": "reused_completed_checkpoint",
                            "total_results": provider_total_results,
                            "article_count": len(accepted),
                            "counters": aggregate,
                            "articles": accepted,
                            "resumed_from_checkpoint": True,
                            "checkpoint_status": "complete",
                            "sheets_accessed": False,
                            "telegram_accessed": False,
                        }
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
                error_message = f"Checkpoint unreadable; starting fresh: {str(error)[:160]}"
                accepted = []
                seen_articles = set()
                seen_pages = set()
                request_count_total = 0
                provider_total_results = 0
                page_token = None
                aggregate = {
                    "received": 0, "accepted": 0, "rejected_metadata": 0,
                    "rejected_date": 0, "rejected_duplicate": 0,
                    "rejected_provider_duplicate": 0, "rejected_irrelevant_tag": 0,
                    "rejected_invalid": 0, "date_samples": [],
                }

    active_session = session or requests.Session()
    request_interval = max(0.0, float(request_interval_seconds))
    last_request_started: float | None = None
    stop_reasons_that_are_failures = {
        "transport_error_no_retry", "rate_limited_no_retry",
        "http_error_no_retry", "invalid_response_no_retry",
        "invalid_page_payload_no_retry", "repeated_page_token",
        "reservation_unavailable_fail_closed",
    }

    def save_checkpoint(status: str, next_page: str | None) -> None:
        if not checkpoint_path:
            return
        state = {
            "checkpoint_version": 2,
            "run_date": today,
            "query_fingerprint": query_fingerprint,
            "status": status,
            "next_page": next_page,
            "seen_pages": sorted(seen_pages),
            "request_count_total": request_count_total,
            "total_results": provider_total_results,
            "counters": aggregate,
            "articles": accepted,
            "http_status": last_http_status,
            "error_code": error_code,
            "error_message": error_message,
            "stop_reason": stop_reason,
            "updated_at_ist": datetime.now(IST).isoformat(),
        }
        _write_newsdata_checkpoint(checkpoint_path, state)

    while request_count_total < request_limit:
        if last_request_started is not None and request_interval:
            elapsed = monotonic_fn() - last_request_started
            wait_seconds = request_interval - elapsed
            if wait_seconds > 0:
                sleep_fn(wait_seconds)

        if before_request is not None:
            try:
                permitted = bool(before_request())
            except Exception as error:
                stop_reason = "reservation_unavailable_fail_closed"
                error_message = str(error)[:240]
                break
            if not permitted:
                stop_reason = "provider_daily_credit_budget_reached"
                break

        last_request_started = monotonic_fn()
        page_params = dict(params)
        if page_token:
            page_params["page"] = page_token
        try:
            response = active_session.get(
                NEWSDATA_NEWS_URL,
                params=page_params,
                headers={
                    "X-ACCESS-KEY": key,
                    "User-Agent": "IndianStockIntelligence/1.0 (daily breaking business news)",
                },
                timeout=25,
            )
        except requests.RequestException as error:
            request_count_total += 1
            request_count_this_invocation += 1
            stop_reason = "transport_error_no_retry"
            error_message = str(error)[:240]
            break

        request_count_total += 1
        request_count_this_invocation += 1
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

        if request_count_total == 1:
            try:
                provider_total_results = int(payload.get("total_results", payload.get("totalResults", 0)) or 0)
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

        next_token = payload.get("next_page") or payload.get("nextPage")
        if not next_token:
            page_token = None
            stop_reason = "no_more_pages"
            save_checkpoint("complete", None)
            break

        next_token = str(next_token).strip()
        if not next_token or next_token in seen_pages or next_token == page_token:
            stop_reason = "repeated_page_token"
            break

        seen_pages.add(next_token)
        page_token = next_token
        pages_since_checkpoint += 1
        if pages_since_checkpoint >= max(1, int(checkpoint_every_pages)):
            save_checkpoint("incomplete", page_token)
            pages_since_checkpoint = 0
    else:
        stop_reason = "request_budget_reached"

    if checkpoint_path and stop_reason != "no_more_pages":
        checkpoint_status = (
            "rate_limited_no_retry"
            if stop_reason == "rate_limited_no_retry"
            else "incomplete"
        )
        save_checkpoint(checkpoint_status, page_token)

    aggregate["accepted"] = len(accepted)
    if stop_reason in stop_reasons_that_are_failures and accepted:
        request_status = "partial_success"
    elif stop_reason in stop_reasons_that_are_failures:
        request_status = "request_failed_no_retry"
    elif stop_reason == "provider_daily_credit_budget_reached" and not accepted:
        request_status = "request_failed_no_retry"
    elif stop_reason == "reservation_unavailable_fail_closed":
        request_status = "request_failed_no_retry"
    else:
        request_status = "partial_success" if page_token else "success"

    checkpoint_status = (
        "complete" if stop_reason == "no_more_pages"
        else "rate_limited_no_retry"
        if stop_reason == "rate_limited_no_retry" and checkpoint_path and request_count_total
        else "incomplete" if checkpoint_path and request_count_total
        else "not_configured"
    )
    return {
        "request_status": request_status,
        "coverage_status": "articles_found" if accepted else "no_eligible_articles",
        "request_count": request_count_total,
        "requests_this_invocation": request_count_this_invocation,
        "credits_used": request_count_total,
        "credits_used_this_invocation": request_count_this_invocation,
        "request_budget": request_limit,
        "max_articles_theoretical": request_count_total * MAX_RESULTS_FREE,
        "stop_reason": stop_reason,
        "http_status": last_http_status,
        "error_code": error_code,
        "error_message": error_message,
        "total_results": provider_total_results,
        "article_count": len(accepted),
        "counters": aggregate,
        "articles": accepted,
        "resumed_from_checkpoint": resumed_from_checkpoint,
        "checkpoint_status": checkpoint_status,
        "sheets_accessed": False,
        "telegram_accessed": False,
    }
