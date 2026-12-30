"""Read-only NewsData.io free-tier adapter for isolated source qualification.

This module is deliberately not imported by stock-intel.py. It performs no
Google Sheets writes and sends no Telegram messages. Every outbound request
is charged pessimistically to a local SQLite quota ledger before it is sent.
No request is retried, including HTTP 429 responses.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

from rss_cache import canonicalize_url

NEWSDATA_URL = "https://newsdata.io/api/2/news"
MAX_QUERY_CHARS = 100
MAX_RESULTS = 10
DAILY_CREDIT_LIMIT = 200
ROLLING_CREDIT_LIMIT = 30
ROLLING_WINDOW_SECONDS = 15 * 60
DEFAULT_CACHE_TTL_SECONDS = 30 * 60
DEFAULT_LEDGER_PATH = ".cache/stock-intel/newsdata-quota.sqlite3"
IST = ZoneInfo("Asia/Kolkata")


class QuotaExceeded(RuntimeError):
    """The local daily or rolling-window safety limit has been reached."""


class NewsDataRunGuard:
    """Run-wide request cap and circuit breaker shared by all query groups."""

    def __init__(self, max_requests: int = 5):
        if isinstance(max_requests, bool) or int(max_requests) != max_requests:
            raise ValueError("max_requests must be an integer")
        if max_requests < 0 or max_requests > ROLLING_CREDIT_LIMIT:
            raise ValueError("max_requests must be between 0 and 30")
        self.max_requests = int(max_requests)
        self.requests_sent = 0
        self.disabled_reason = ""

    @property
    def disabled(self) -> bool:
        return bool(self.disabled_reason)

    def disable(self, reason: str) -> None:
        if not self.disabled_reason:
            self.disabled_reason = str(reason)[:240]

    def can_send(self) -> bool:
        return not self.disabled and self.requests_sent < self.max_requests


class NewsDataQuotaLedger:
    """Persistent, pessimistic free-plan quota counter and response cache.

    The ledger counts every HTTP attempt before sending it. This can overcount
    non-billable errors, but can never undercount an attempted credit. Use one
    ledger file shared by serialized NewsData jobs; do not create a fresh file
    for every stock or query.
    """

    def __init__(
        self,
        db_path: str | os.PathLike[str] = DEFAULT_LEDGER_PATH,
        *,
        daily_limit: int = DAILY_CREDIT_LIMIT,
        rolling_limit: int = ROLLING_CREDIT_LIMIT,
        rolling_window_seconds: int = ROLLING_WINDOW_SECONDS,
    ):
        if daily_limit <= 0 or rolling_limit <= 0 or rolling_window_seconds <= 0:
            raise ValueError("quota limits must be positive")
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.daily_limit = int(daily_limit)
        self.rolling_limit = int(rolling_limit)
        self.rolling_window_seconds = int(rolling_window_seconds)
        self.conn = sqlite3.connect(self.db_path, timeout=15, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._initialize()

    def _initialize(self) -> None:
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS newsdata_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                requested_at REAL NOT NULL,
                ist_day TEXT NOT NULL,
                reserved_credits INTEGER NOT NULL CHECK(reserved_credits > 0)
            );
            CREATE INDEX IF NOT EXISTS idx_newsdata_day
                ON newsdata_requests(ist_day);
            CREATE INDEX IF NOT EXISTS idx_newsdata_requested_at
                ON newsdata_requests(requested_at);
            CREATE TABLE IF NOT EXISTS newsdata_cache (
                cache_key TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                payload_json TEXT NOT NULL
            );
        """)
        self.conn.commit()

    @staticmethod
    def _now(now: datetime | None = None) -> datetime:
        value = now or datetime.now(timezone.utc)
        if value.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        return value.astimezone(IST)

    @staticmethod
    def cache_key(params: dict[str, Any]) -> str:
        # Authentication is only sent in a header and is never part of a key.
        encoded = json.dumps(
            {"provider": "newsdata", "endpoint": NEWSDATA_URL, "params": params},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def reserve(self, *, now: datetime | None = None, units: int = 1) -> None:
        if isinstance(units, bool) or int(units) != units or units <= 0:
            raise ValueError("units must be a positive integer")
        local = self._now(now)
        timestamp = local.timestamp()
        day = local.date().isoformat()
        cutoff = timestamp - self.rolling_window_seconds

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            daily_row = self.conn.execute(
                "SELECT COALESCE(SUM(reserved_credits), 0) AS used "
                "FROM newsdata_requests WHERE ist_day=?",
                (day,),
            ).fetchone()
            rolling_row = self.conn.execute(
                "SELECT COALESCE(SUM(reserved_credits), 0) AS used "
                "FROM newsdata_requests WHERE requested_at>=?",
                (cutoff,),
            ).fetchone()
            daily_used = int(daily_row["used"])
            rolling_used = int(rolling_row["used"])
            if daily_used + units > self.daily_limit:
                raise QuotaExceeded("NewsData daily free-plan credit limit reached")
            if rolling_used + units > self.rolling_limit:
                raise QuotaExceeded("NewsData 15-minute free-plan rate limit reached")
            self.conn.execute(
                "INSERT INTO newsdata_requests(requested_at, ist_day, reserved_credits) "
                "VALUES(?,?,?)",
                (timestamp, day, int(units)),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def usage(self, *, now: datetime | None = None) -> dict[str, int]:
        local = self._now(now)
        timestamp = local.timestamp()
        day = local.date().isoformat()
        daily = self.conn.execute(
            "SELECT COALESCE(SUM(reserved_credits), 0) AS used "
            "FROM newsdata_requests WHERE ist_day=?",
            (day,),
        ).fetchone()["used"]
        rolling = self.conn.execute(
            "SELECT COALESCE(SUM(reserved_credits), 0) AS used "
            "FROM newsdata_requests WHERE requested_at>=?",
            (timestamp - self.rolling_window_seconds,),
        ).fetchone()["used"]
        return {
            "daily_used": int(daily),
            "daily_limit": self.daily_limit,
            "rolling_used": int(rolling),
            "rolling_limit": self.rolling_limit,
        }

    def cache_get(
        self, cache_key: str, *, now: datetime | None = None
    ) -> dict[str, Any] | None:
        timestamp = self._now(now).timestamp()
        row = self.conn.execute(
            "SELECT expires_at, payload_json FROM newsdata_cache WHERE cache_key=?",
            (cache_key,),
        ).fetchone()
        if row is None:
            return None
        if float(row["expires_at"]) <= timestamp:
            self.conn.execute(
                "DELETE FROM newsdata_cache WHERE cache_key=?", (cache_key,)
            )
            self.conn.commit()
            return None
        payload = json.loads(row["payload_json"])
        return payload if isinstance(payload, dict) else None

    def cache_set(
        self,
        cache_key: str,
        payload: dict[str, Any],
        *,
        ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
        now: datetime | None = None,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("cache ttl must be positive")
        timestamp = self._now(now).timestamp()
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        self.conn.execute(
            "INSERT OR REPLACE INTO newsdata_cache"
            "(cache_key, created_at, expires_at, payload_json) VALUES(?,?,?,?)",
            (cache_key, timestamp, timestamp + ttl_seconds, encoded),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


def _safe_phrase(value: str) -> str:
    phrase = re.sub(r"[^A-Za-z0-9&.' -]", " ", str(value or ""))
    phrase = re.sub(r"\s+", " ", phrase).strip()
    if len(phrase) < 3:
        raise ValueError("Company phrase is too short")
    return phrase


def _query_for_phrases(phrases: list[str]) -> str:
    terms = [f'"{phrase}"' for phrase in phrases]
    return "(" + " OR ".join(terms) + ")" if len(terms) > 1 else terms[0]


def build_query_groups(
    companies: list[str], *, max_chars: int = MAX_QUERY_CHARS
) -> list[str]:
    """Pack each input phrase exactly once into <=100-character OR queries."""
    if max_chars < 10 or max_chars > MAX_QUERY_CHARS:
        raise ValueError("Free-plan query limit must be between 10 and 100 characters")
    unique_phrases: list[str] = []
    seen: set[str] = set()
    for raw in companies or []:
        phrase = _safe_phrase(raw)
        key = phrase.casefold()
        if key not in seen:
            seen.add(key)
            unique_phrases.append(phrase)

    groups: list[str] = []
    pending: list[str] = []
    for phrase in unique_phrases:
        candidate = pending + [phrase]
        if len(_query_for_phrases(candidate)) <= max_chars:
            pending = candidate
            continue
        if not pending:
            raise ValueError(
                f"Company phrase cannot fit free-plan query limit: {phrase}"
            )
        groups.append(_query_for_phrases(pending))
        pending = [phrase]
        if len(_query_for_phrases(pending)) > max_chars:
            raise ValueError(
                f"Company phrase cannot fit free-plan query limit: {phrase}"
            )
    if pending:
        groups.append(_query_for_phrases(pending))
    return groups


def _contains_phrase(text: str, phrase: str) -> bool:
    return bool(
        re.search(
            r"(?<![A-Za-z0-9])" + re.escape(phrase) + r"(?![A-Za-z0-9])",
            text,
            flags=re.IGNORECASE,
        )
    )


def _normalize_article(raw: dict[str, Any], phrases: list[str]) -> dict[str, Any] | None:
    title = str(raw.get("title") or "").strip()
    link = str(raw.get("link") or "").strip()
    published = str(raw.get("pubDate") or raw.get("pubDateTZ") or "").strip()
    parsed_url = urlparse(link)
    if (
        not title
        or not published
        or parsed_url.scheme.lower() != "https"
        or not parsed_url.hostname
        or parsed_url.username
        or parsed_url.password
    ):
        return None

    description = str(raw.get("description") or "").strip()
    searchable = title + " " + description
    matched = [phrase for phrase in phrases if _contains_phrase(searchable, phrase)]
    country = raw.get("country") or []
    language = raw.get("language") or []
    if isinstance(country, list):
        country = ",".join(str(item) for item in country)
    if isinstance(language, list):
        language = ",".join(str(item) for item in language)

    return {
        "title": title[:500],
        "link": link[:2048],
        "published": published[:80],
        "source": str(raw.get("source_name") or raw.get("source_id") or "NewsData.io")[:160],
        "description": description[:2000],
        "provider": "NewsData.io",
        "provider_article_id": str(raw.get("article_id") or "")[:200],
        "country": str(country)[:80],
        "language": str(language)[:80],
        "matched_company_terms": matched,
        "match_type": "direct_candidate" if matched else "context_candidate",
    }


def normalize_newsdata_payload(
    payload: Any, company_phrases: list[str]
) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise ValueError("NewsData.io response status is not success")
    raw_articles = payload.get("results") or []
    if not isinstance(raw_articles, list):
        raise ValueError("NewsData.io results must be a list")
    phrases = [_safe_phrase(item) for item in company_phrases]
    articles: list[dict[str, Any]] = []
    for raw in raw_articles[:MAX_RESULTS]:
        if isinstance(raw, dict):
            article = _normalize_article(raw, phrases)
            if article:
                articles.append(article)
    return articles


def _merge_articles(
    destination: dict[str, dict[str, Any]], articles: list[dict[str, Any]]
) -> None:
    for article in articles:
        key = canonicalize_url(article.get("link", ""))
        if not key:
            continue
        existing = destination.get(key)
        if existing is None:
            destination[key] = dict(article)
            continue
        terms = set(existing.get("matched_company_terms") or [])
        terms.update(article.get("matched_company_terms") or [])
        existing["matched_company_terms"] = sorted(terms)
        if terms:
            existing["match_type"] = "direct_candidate"
        if not existing.get("description") and article.get("description"):
            existing["description"] = article["description"]


def _coverage_status(total_results: int, articles: list[dict[str, Any]]) -> str:
    if any(item.get("match_type") == "direct_candidate" for item in articles):
        return "direct_company_candidates"
    if total_results > 0 or articles:
        return "articles_without_direct_company_match"
    return "no_results"


def search_newsdata_once(
    company_phrases: list[str] | None = None,
    *,
    session=None,
    api_key: str | None = None,
    ledger: NewsDataQuotaLedger | None = None,
    run_guard: NewsDataRunGuard | None = None,
    country: str | None = "in",
    language: str = "en",
    max_requests: int = 5,
    cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Search every query group up to the shared run cap; never retry.

    run_guard must be shared across multiple invocations in one workflow run.
    The daily and rolling ledger should be shared and persisted across runs.
    """
    key = (
        api_key if api_key is not None
        else os.environ.get("NEWSDATA_API_KEY")
        or os.environ.get("NEWS_DATA_API_KEY", "")
    ).strip()
    phrases = list(company_phrases or [])
    report: dict[str, Any] = {
        "provider": "NewsData.io",
        "plan_assumption": "free_personal_use",
        "request_status": "not_started",
        "coverage_status": "not_evaluated",
        "query_groups": [],
        "groups_attempted": 0,
        "groups_skipped": 0,
        "request_count": 0,
        "retries": 0,
        "max_results_per_request": MAX_RESULTS,
        "free_plan_daily_credit_limit": DAILY_CREDIT_LIMIT,
        "free_plan_rolling_limit": ROLLING_CREDIT_LIMIT,
        "free_plan_rolling_window_seconds": ROLLING_WINDOW_SECONDS,
        "free_plan_publication_delay_hours": 12,
        "sheets_accessed": False,
        "telegram_accessed": False,
        "articles": [],
        "total_results": 0,
        "article_count": 0,
        "direct_candidate_count": 0,
        "publisher_names": [],
    }
    if not key:
        report["request_status"] = "skipped_no_api_key"
        report["reason"] = "No NewsData API key configured; no request was sent."
        return report

    try:
        query_groups = build_query_groups(phrases)
    except ValueError as exc:
        report["request_status"] = "invalid_query"
        report["reason"] = str(exc)[:240]
        return report
    report["query_groups"] = query_groups
    if not query_groups:
        report["request_status"] = "no_query_terms"
        return report

    if isinstance(max_requests, bool) or int(max_requests) != max_requests:
        raise ValueError("max_requests must be an integer")
    if max_requests < 0 or max_requests > ROLLING_CREDIT_LIMIT:
        raise ValueError("max_requests must be between 0 and 30")
    active_guard = run_guard or NewsDataRunGuard(max_requests=max_requests)
    active_ledger = ledger or NewsDataQuotaLedger()
    active_session = session or requests.Session()
    unique_articles: dict[str, dict[str, Any]] = {}
    group_errors = 0
    successful_groups = 0
    any_cached = False
    attempted_groups = 0

    for query in query_groups:
        params: dict[str, Any] = {
            "q": query,
            "language": language,
            "size": MAX_RESULTS,
        }
        if country:
            params["country"] = country
        cache_key = active_ledger.cache_key(params)
        cached = active_ledger.cache_get(cache_key, now=now)
        if cached is not None:
            any_cached = True
            attempted_groups += 1
            successful_groups += 1
            report["total_results"] += int(cached.get("total_results") or 0)
            _merge_articles(unique_articles, cached.get("articles") or [])
            continue

        if not active_guard.can_send():
            break
        try:
            active_ledger.reserve(now=now)
        except QuotaExceeded as exc:
            active_guard.disable(str(exc))
            report["request_status"] = "quota_limited_no_retry"
            report["reason"] = str(exc)[:240]
            break

        active_guard.requests_sent += 1
        report["request_count"] += 1
        attempted_groups += 1
        report["groups_attempted"] = attempted_groups
        try:
            response = active_session.get(
                NEWSDATA_URL,
                params=params,
                headers={
                    "X-ACCESS-KEY": key,
                    "User-Agent": "IndianStockIntelligence/1.0 (read-only NewsData validation)",
                },
                timeout=25,
            )
        except requests.RequestException as exc:
            group_errors += 1
            active_guard.disable(type(exc).__name__ + ": no retry")
            report["reason"] = type(exc).__name__ + "; no retry."
            break
        except Exception as exc:
            group_errors += 1
            active_guard.disable(type(exc).__name__ + ": no retry")
            report["reason"] = type(exc).__name__ + "; no retry."
            break

        status_code = int(getattr(response, "status_code", 0) or 0)
        report.setdefault("http_statuses", []).append(status_code)
        if status_code != 200:
            group_errors += 1
            report["request_status"] = (
                "rate_limited_no_retry" if status_code == 429 else "request_failed_no_retry"
            )
            report["error_http_status"] = status_code
            active_guard.disable(f"HTTP {status_code}; no retry.")
            break

        try:
            payload = response.json()
        except (ValueError, TypeError):
            group_errors += 1
            report["request_status"] = "invalid_json_no_retry"
            active_guard.disable("Invalid JSON response; no retry.")
            break

        try:
            articles = normalize_newsdata_payload(payload, phrases)
        except ValueError as exc:
            group_errors += 1
            report["request_status"] = "invalid_response_no_retry"
            report["reason"] = str(exc)[:240]
            active_guard.disable("Invalid provider response; no retry.")
            break

        total_results = max(0, int(payload.get("totalResults") or 0))
        group_payload = {"total_results": total_results, "articles": articles}
        active_ledger.cache_set(
            cache_key, group_payload, ttl_seconds=cache_ttl_seconds, now=now
        )
        report["total_results"] += total_results
        _merge_articles(unique_articles, articles)
        successful_groups += 1

    report["groups_attempted"] = attempted_groups
    report["groups_skipped"] = max(0, len(query_groups) - attempted_groups)
    report["run_requests_sent"] = active_guard.requests_sent
    report["run_circuit_open"] = active_guard.disabled
    if active_guard.disabled_reason:
        report["run_circuit_reason"] = active_guard.disabled_reason
    report["articles"] = list(unique_articles.values())
    report["article_count"] = len(report["articles"])
    report["direct_candidate_count"] = sum(
        item.get("match_type") == "direct_candidate" for item in report["articles"]
    )
    report["publisher_names"] = sorted({
        str(item.get("source") or "") for item in report["articles"] if item.get("source")
    })[:20]
    report["coverage_status"] = _coverage_status(
        report["total_results"], report["articles"]
    )

    if report.get("request_status") == "quota_limited_no_retry":
        pass
    elif group_errors and successful_groups:
        report["request_status"] = "partial_success_no_retry"
    elif group_errors:
        if report.get("request_status") in {
            "rate_limited_no_retry", "invalid_json_no_retry", "invalid_response_no_retry"
        }:
            pass
        else:
            report["request_status"] = "request_failed_no_retry"
    elif report["groups_skipped"] > 0:
        report["request_status"] = (
            "partial_due_to_run_limit" if active_guard.disabled
            else "partial_due_to_request_cap"
        )
    elif successful_groups > 0 and report["request_count"] == 0 and any_cached:
        report["request_status"] = "success_from_cache"
    elif successful_groups > 0:
        report["request_status"] = "success"
    else:
        report["request_status"] = "not_run"

    report["quota_usage"] = active_ledger.usage(now=now)
    return report
