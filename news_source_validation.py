"""Read-only qualification probes for eGazette and NewsAPI.org.

eGazette is treated as an official Gazette/notification catalogue, not a
stock-news RSS source. NewsAPI.org is tested only when NEWSAPI_KEY is provided
as a GitHub Actions secret; its free Developer plan is not production-eligible.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import requests


EGazette_URL = "https://egazette.gov.in/Default.aspx"
NEWSAPI_URL = "https://newsapi.org/v2/everything"
HEADERS = {
    "User-Agent": "IndianStockIntelligence/1.0 (+read-only public-source validation)"
}


class GazettePageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.rows = 0
        self._in_row = False
        self._row_text = []
        self.row_samples = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag.lower() == "a" and attrs.get("href"):
            self.links.append((attrs.get("href", ""), attrs.get("title", "")))
        if tag.lower() == "tr":
            self._in_row = True
            self._row_text = []

    def handle_data(self, data):
        if self._in_row and data.strip():
            self._row_text.append(data.strip())

    def handle_endtag(self, tag):
        if tag.lower() == "tr" and self._in_row:
            if self._row_text:
                self.rows += 1
                if len(self.row_samples) < 5:
                    self.row_samples.append(" ".join(self._row_text)[:180])
            self._in_row = False
            self._row_text = []


def summarize_newsapi_payload(payload: dict) -> dict:
    """Return sanitized result metadata; never persist article body or API key."""
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        return {"ok": False, "error_code": (payload or {}).get("code", "invalid_response")}
    articles = payload.get("articles") or []
    sources = sorted({
        str(article.get("source", {}).get("name", "")).strip()
        for article in articles
        if isinstance(article, dict) and isinstance(article.get("source"), dict)
        and article.get("source", {}).get("name")
    })
    dates = sorted({
        str(article.get("publishedAt", ""))[:10]
        for article in articles
        if isinstance(article, dict) and article.get("publishedAt")
    })
    return {
        "ok": True,
        "total_results": int(payload.get("totalResults") or 0),
        "returned_articles": len(articles),
        "publisher_count": len(sources),
        "publisher_sample": sources[:10],
        "published_date_min": dates[0] if dates else None,
        "published_date_max": dates[-1] if dates else None,
    }


def probe_egazette(session=None) -> dict:
    session = session or requests.Session()
    result = {
        "source": "eGazette of India",
        "url": EGazette_URL,
        "source_role": "official_gazette_notifications",
        "status": "unavailable",
        "is_rss_api": False,
        "retries": 0,
    }
    try:
        response = session.get(EGazette_URL, headers=HEADERS, timeout=25)
        result["http_status"] = response.status_code
        result["content_type"] = response.headers.get("Content-Type", "")
        result["bytes"] = len(response.content)
        if response.status_code != 200:
            result["reason"] = "Official portal did not return HTTP 200; no retry."
            return result
        html = response.text[:5_000_000]
        parser = GazettePageParser()
        parser.feed(html)
        parsed_links = []
        for href, label in parser.links:
            absolute = requests.compat.urljoin(EGazette_URL, href)
            parsed = urlparse(absolute)
            if parsed.scheme == "https" and parsed.hostname == "egazette.gov.in":
                if parsed.path.lower().endswith(".pdf") or "download" in (label or "").lower():
                    parsed_links.append(parsed.path[:240])
        result.update({
            "status": "homepage_retrieved",
            "table_rows_with_text": parser.rows,
            "download_link_count": len(set(parsed_links)),
            "download_path_samples": sorted(set(parsed_links))[:5],
            "row_samples": parser.row_samples,
            "machine_feed_status": "not_documented_or_discovered",
            "integration_recommendation": (
                "Do not add as RSS/news feed. Consider only a later, separately "
                "approved notification-catalogue adapter if listing rows and "
                "stable direct PDF links are consistently exposed."
            ),
        })
        if parser.rows == 0 or not parsed_links:
            result["status"] = "homepage_retrieved_but_listing_not_machine_ready"
    except requests.RequestException as exc:
        result["reason"] = type(exc).__name__ + "; no retry."
    return result


def probe_newsapi(session=None, api_key=None) -> dict:
    key = (api_key if api_key is not None else os.environ.get("NEWSAPI_KEY", "")).strip()
    result = {
        "source": "NewsAPI.org",
        "status": "skipped_no_api_key",
        "production_eligible_free_plan": False,
        "developer_plan_usage": "development_and_testing_only",
        "retries": 0,
        "queries": 0,
    }
    if not key:
        result["reason"] = "NEWSAPI_KEY is not configured; no request sent."
        return result

    session = session or requests.Session()
    today = datetime.now(timezone.utc).date()
    params = {
        "q": '"Reliance Industries"',
        "from": (today - timedelta(days=30)).isoformat(),
        "to": today.isoformat(),
        "sortBy": "publishedAt",
        "language": "en",
        "pageSize": 5,
    }
    try:
        response = session.get(
            NEWSAPI_URL,
            params=params,
            headers={**HEADERS, "X-Api-Key": key},
            timeout=25,
        )
        result["http_status"] = response.status_code
        result["queries"] = 1
        if response.status_code != 200:
            try:
                err = response.json()
                result["error_code"] = err.get("code", "http_error")
                result["error_message"] = str(err.get("message", ""))[:160]
            except ValueError:
                result["error_code"] = "non_json_error"
            result["status"] = "request_failed"
            return result
        summary = summarize_newsapi_payload(response.json())
        result.update(summary)
        result["status"] = "passed" if summary.get("ok") else "invalid_response"
    except (requests.RequestException, ValueError) as exc:
        result["status"] = "request_failed"
        result["error_type"] = type(exc).__name__
    return result


def run_live() -> dict:
    session = requests.Session()
    return {
        "mode": "read_only_news_source_qualification",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "sheets_accessed": False,
        "telegram_accessed": False,
        "egazette": probe_egazette(session),
        "newsapi": probe_newsapi(session),
        "finished_at": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    report = run_live()
    Path("news-source-validation.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, indent=2))
    print("NEWS_SOURCE_PROBE=COMPLETED")
