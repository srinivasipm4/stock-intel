"""Three-request maximum read-only NewsData.io sample comparison."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from newsdata_free import (
    NewsDataQuotaLedger,
    NewsDataRunGuard,
    search_newsdata_once,
)


def run_live_probe() -> dict:
    key = os.environ.get("NEWSDATA_API_KEY") or os.environ.get("NEWS_DATA_API_KEY", "")
    report = {
        "provider": "NewsData.io",
        "mode": "isolated_read_only_validation",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "request_budget": 3,
        "sheets_accessed": False,
        "telegram_accessed": False,
        "checks": [],
    }
    if not key.strip():
        report["status"] = "skipped_no_api_key"
        report["reason"] = "No API key configured; no request sent."
        return report

    ledger = NewsDataQuotaLedger()
    guard = NewsDataRunGuard(max_requests=3)
    checks = [
        ("reliance_india_publishers", ["Reliance Industries"], "in"),
        ("reliance_all_publishers", ["Reliance Industries"], None),
        ("two_company_or_query", ["Tata Motors", "State Bank of India"], "in"),
    ]
    try:
        for name, phrases, country in checks:
            if guard.disabled:
                break
            result = search_newsdata_once(
                phrases,
                api_key=key,
                ledger=ledger,
                run_guard=guard,
                country=country,
                max_requests=3,
            )
            report["checks"].append({
                "name": name,
                "country_filter": country,
                "request_status": result["request_status"],
                "coverage_status": result["coverage_status"],
                "query_groups": result["query_groups"],
                "request_count": result["request_count"],
                "groups_attempted": result["groups_attempted"],
                "groups_skipped": result["groups_skipped"],
                "total_results": result["total_results"],
                "article_count": result["article_count"],
                "direct_candidate_count": result["direct_candidate_count"],
                "publisher_names": result["publisher_names"],
                "articles": result["articles"],
                "reason": result.get("reason") or result.get("run_circuit_reason", ""),
            })
        report["status"] = (
            "completed_with_live_requests" if guard.requests_sent else "completed_without_live_requests"
        )
        report["run_requests_sent"] = guard.requests_sent
        report["run_circuit_open"] = guard.disabled
        report["run_circuit_reason"] = guard.disabled_reason
        report["quota_usage"] = ledger.usage()
        report["decision_signal"] = (
            "direct_candidates_found"
            if any(c["direct_candidate_count"] for c in report["checks"])
            else "no_direct_candidates_in_test_sample"
        )
    finally:
        ledger.close()

    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    return report


if __name__ == "__main__":
    result = run_live_probe()
    Path("newsdata-live-validation.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps({
        "status": result.get("status"),
        "decision_signal": result.get("decision_signal"),
        "run_requests_sent": result.get("run_requests_sent", 0),
        "checks": [
            {
                "name": item["name"],
                "request_status": item["request_status"],
                "coverage_status": item["coverage_status"],
                "total_results": item["total_results"],
                "direct_candidate_count": item["direct_candidate_count"],
            }
            for item in result.get("checks", [])
        ],
        "sheets_accessed": False,
        "telegram_accessed": False,
    }, indent=2))
    print("NEWSDATA_TRANSPORT_PROBE=COMPLETED")
