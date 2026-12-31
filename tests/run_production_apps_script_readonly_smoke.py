"""Read-only smoke checks for the deployed production Apps Script web app.

Every state-changing route is called with dryRun=True. The remaining routes
are read-only. This script must only be run after an operator confirms that
the final production Code.gs has been deployed.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone

import requests


def post(url: str, secret: str, payload: dict, *, secret_override: str | None = None) -> dict:
    body = dict(payload)
    body["secret"] = secret if secret_override is None else secret_override
    response = requests.post(url, json=body, timeout=30, allow_redirects=True)
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict):
        raise RuntimeError("Apps Script returned a non-object JSON response.")
    return result


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> int:
    url = os.environ.get("ALERT_WEB_APP_URL", "").strip()
    secret = os.environ.get("ALERT_API_SECRET", "").strip()
    if not url.startswith("https://script.google.com/macros/s/") or not url.endswith("/exec"):
        raise RuntimeError("ALERT_WEB_APP_URL is missing or is not a production Apps Script /exec URL.")
    if not secret:
        raise RuntimeError("ALERT_API_SECRET is missing.")

    invalid = post(url, secret, {"type": "daily_batch_get_latest"}, secret_override="invalid-readonly-smoke-secret")
    require(invalid.get("success") is False and invalid.get("error") == "Unauthorized",
            "Production endpoint did not reject an invalid secret.")

    tavily = post(url, secret, {
        "type": "provider_usage_reserve",
        "provider": "TAVILY",
        "purpose": "MAINWATCHLIST_DAILY",
        "credits": 2,
        "dryRun": True,
    })
    require(tavily.get("success") is True and tavily.get("dryRun") is True,
            "Tavily dry-run reservation failed.")
    require(tavily.get("limit") == 950 and tavily.get("mainwatchlistLimit") == 300
            and tavily.get("watchlistLimit") == 500 and tavily.get("reserveLimit") == 150,
            "Deployed Tavily allocation does not match the reviewed 300/500/150 budget.")

    newsdata = post(url, secret, {
        "type": "provider_usage_reserve",
        "provider": "NEWSDATA.IO",
        "purpose": "MAINWATCHLIST_DAILY",
        "credits": 1,
        "dryRun": True,
    })
    require(newsdata.get("success") is True and newsdata.get("dryRun") is True,
            "NewsData dry-run reservation failed.")
    require(newsdata.get("limit") == 200 and newsdata.get("rateLimit") == 30
            and newsdata.get("rateWindowMinutes") == 15 and newsdata.get("windowHours") == 24,
            "Deployed NewsData ledger is missing the 200/24-hour and 30/15-minute guards.")

    today = datetime.now(timezone.utc).date().isoformat()
    article = {
        "publishedDate": today,
        "publishedTimestamp": datetime.now(timezone.utc).isoformat(),
        "collectedDate": today,
        "headline": "=1+1",
        "source": "@readonly-smoke",
        "articleUrl": f"https://example.invalid/stock-intelligence-readonly-smoke/{time.time_ns()}",
        "matchedStockCodes": "=CMD()",
        "matchedStockNames": "@SUM(1,1)",
        "relevanceScore": 0,
        "alertStatus": "COLLECTED",
        "lastAnalysedDate": "",
    }
    archive = post(url, secret, {"type": "news_batch", "articles": [article], "dryRun": True})
    require(archive.get("success") is True and archive.get("dryRun") is True
            and archive.get("appended") == 1 and archive.get("rejected") == 0,
            "Production news_batch dry-run did not accept the test article.")

    latest = post(url, secret, {"type": "daily_batch_get_latest"})
    require(latest.get("success") is True and isinstance(latest.get("records"), list),
            "Production Daily_Batch_Log read-only route failed.")

    print(json.dumps({
        "invalid_secret_rejected": True,
        "tavily_budget": {
            "limit": tavily.get("limit"),
            "mainwatchlist": tavily.get("mainwatchlistLimit"),
            "watchlist": tavily.get("watchlistLimit"),
            "reserve": tavily.get("reserveLimit"),
        },
        "newsdata_budget": {
            "rolling_24h_limit": newsdata.get("limit"),
            "rolling_15m_limit": newsdata.get("rateLimit"),
            "rolling_15m_window_minutes": newsdata.get("rateWindowMinutes"),
        },
        "news_batch_dry_run": {
            "appended": archive.get("appended"),
            "rejected": archive.get("rejected"),
        },
        "daily_batch_read_only_records": len(latest["records"]),
        "production_writes": 0,
        "provider_api_calls": 0,
    }, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"PRODUCTION READ-ONLY SMOKE FAILED: {exc}", file=sys.stderr)
        raise
