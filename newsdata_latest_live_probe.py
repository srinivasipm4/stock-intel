"""One-request read-only NewsData.io v2 News endpoint smoke test."""
from __future__ import annotations

import json
import os
from pathlib import Path

import requests

from newsdata_latest import fetch_latest_business_news

def reserve_newsdata_credit() -> bool:
    """Reserve the diagnostic request against the shared Apps Script ledger."""
    api_url = os.getenv("ALERT_WEB_APP_URL")
    api_secret = os.getenv("ALERT_API_SECRET")
    if not api_url or not api_secret:
        print("NEWSDATA_RESERVATION=not_configured")
        return False
    try:
        response = requests.post(
            api_url,
            json={
                "secret": api_secret,
                "type": "provider_usage_reserve",
                "provider": "NewsData.io",
                "purpose": "MAINWATCHLIST_DAILY",
                "credits": 1,
            },
            timeout=20,
        )
        response.raise_for_status()
        result = response.json()
        allowed = bool(result.get("success") and result.get("allowed"))
        print("NEWSDATA_RESERVATION_ALLOWED=" + str(allowed).lower())
        return allowed
    except Exception as error:
        print("NEWSDATA_RESERVATION_ERROR=" + str(error)[:200])
        return False


if __name__ == "__main__":
    key = os.getenv("NEWSDATA_API_KEY") or os.getenv("NEWS_DATA_API_KEY", "")
    report = fetch_latest_business_news(
        key, max_requests=1, before_request=reserve_newsdata_credit
    )
    Path("newsdata-latest-live-report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, default=str),
        encoding="utf-8",
    )
    print("NEWSDATA_API_VERSION=2")
    print("NEWSDATA_LATEST_REQUEST_STATUS=" + str(report.get("request_status")))
    print("NEWSDATA_LATEST_HTTP_STATUS=" + str(report.get("http_status", "n/a")))
    print("NEWSDATA_LATEST_ERROR_CODE=" + str(report.get("error_code", "n/a")))
    print("NEWSDATA_LATEST_ERROR_MESSAGE=" + str(report.get("error_message", "n/a"))[:240])
    print("NEWSDATA_LATEST_COVERAGE_STATUS=" + str(report.get("coverage_status")))
    print("NEWSDATA_LATEST_ARTICLE_COUNT=" + str(report.get("article_count", 0)))
    print("NEWSDATA_LATEST_CREDITS_USED=" + str(report.get("credits_used", 0)))
    print("NEWSDATA_LATEST_STOP_REASON=" + str(report.get("stop_reason", "n/a")))
    print("NEWSDATA_LATEST_COUNTERS=" + json.dumps(report.get("counters", {}), sort_keys=True))
    print("NEWSDATA_LATEST_DATE_SAMPLES=" + json.dumps(report.get("counters", {}).get("date_samples", []), sort_keys=True))
    print("SHEETS_ACCESSED=false TELEGRAM_ACCESSED=false")
