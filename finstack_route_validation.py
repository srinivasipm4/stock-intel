#!/usr/bin/env python3
"""Offline route/policy validation for Finstack 0.8.0.

This script imports Finstack, inspects its source policy and dry-runs routes.
It makes no HTTP requests and does not fetch, write Sheets, or send Telegram.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def _source_status(terms, key):
    rows = terms.loc[terms["key"] == key]
    if rows.empty:
        return None
    return str(rows.iloc[0]["status"])


def _ready_sources(frame):
    return sorted({
        str(row.get("source", ""))
        for row in frame.to_dict(orient="records")
        if row.get("status") == "ready"
    })


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="finstack-route-check-") as home:
        os.environ["FINSTACK_HOME"] = home
        os.environ["FINSTACK_POLICY"] = "permitted"

        import finstack as fs

        fs.configure(policy="permitted", FINSTACK_HOME=home)
        terms = fs.terms()

        required_permitted = {"wbgapi", "feedparser", "gdeltdoc"}
        restricted_india = {"nse", "bse", "jugaad_data", "screener", "yfinance"}
        term_status = {
            key: _source_status(terms, key)
            for key in sorted(required_permitted | restricted_india)
        }

        problems = []
        for key in required_permitted:
            if term_status[key] != "permitted":
                problems.append(f"{key} should be permitted, got {term_status[key]!r}")
        for key in restricted_india:
            if term_status[key] != "restricted":
                problems.append(f"{key} should be restricted, got {term_status[key]!r}")

        macro_route = fs.route("macro", "wb:NY.GDP.MKTP.CD/IND")
        macro_ready = _ready_sources(macro_route)
        if "wbgapi" not in macro_ready:
            problems.append(f"World Bank macro route not ready; ready sources={macro_ready}")

        news_route = fs.route(
            "news", query="Reserve Bank of India", country="IN", period="7d", n=20
        )
        news_ready = _ready_sources(news_route)
        if not {"feedparser", "gdeltdoc"}.issubset(set(news_ready)):
            problems.append(f"Permitted news routes missing; ready sources={news_ready}")

        company_route = fs.route("india_company_financials", "RELIANCE")
        company_ready = _ready_sources(company_route)
        # The policy boundary is the test: none of the website-scraping
        # India fundamentals adapters should become ready in permitted mode.
        if company_ready:
            problems.append(
                "Restricted India company-fundamentals sources were unexpectedly ready: "
                + ", ".join(company_ready)
            )

        report = {
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "finstack_version": getattr(fs, "__version__", "unknown"),
            "policy": "permitted",
            "network_requests_made": 0,
            "term_status": term_status,
            "macro_ready_sources": macro_ready,
            "news_ready_sources": news_ready,
            "india_company_financials_ready_sources": company_ready,
            "india_company_financials_fetch_performed": False,
            "problems": problems,
        }
        print(json.dumps(report, indent=2))
        return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
