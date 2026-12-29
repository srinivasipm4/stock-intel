#!/usr/bin/env python3
"""Read-only Finstack due-diligence pilot.

Only sources classified as permitted by Finstack are used. This pilot does
not query NSE/BSE website scrapers, Screener, Yahoo, TradingView, brokers,
or any source requiring a paid plan or credential.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ALLOWED_SOURCE_KEYS = {"builtin:worldbank", "wbgapi", "feedparser", "gdeltdoc"}
REPORT_PATH = Path("finstack-validation.json")


def enforce_source_allowlist(source_keys: list[str]) -> None:
    """Fail closed if a requested source is not on the reviewed allowlist."""
    unexpected = sorted(set(source_keys) - ALLOWED_SOURCE_KEYS)
    if unexpected:
        raise ValueError(f"Finstack source(s) not approved for this pilot: {unexpected}")


def frame_summary(frame: Any) -> dict[str, Any]:
    """Return a small, non-sensitive result summary without dumping datasets."""
    attrs = getattr(frame, "attrs", {}) or {}
    return {
        "rows": int(len(frame)),
        "columns": [str(column) for column in getattr(frame, "columns", [])],
        "source": str(attrs.get("source") or ""),
        "attempts": attrs.get("attempts", []),
        "issues": attrs.get("issues", []),
        "sample": frame.head(3).to_dict(orient="records") if len(frame) else [],
    }


def route_summary(frame: Any, expected_sources: set[str]) -> dict[str, Any]:
    rows = frame.to_dict(orient="records")
    ready = sorted({str(row.get("source", "")) for row in rows if row.get("status") == "ready"})
    unexpected = sorted(set(ready) - expected_sources)
    if unexpected:
        raise ValueError(f"Unexpected ready Finstack route(s) under permitted policy: {unexpected}")
    return {"routes": rows, "ready_sources": ready, "unexpected_ready_sources": unexpected}


def main() -> int:
    report: dict[str, Any] = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "mode": "read_only_permitted_sources",
        "allowed_source_keys": sorted(ALLOWED_SOURCE_KEYS),
        "checks": {},
        "warnings": [],
    }
    exit_code = 0

    # Keep Finstack cache/config temporary so this diagnostic leaves no state
    # on the runner and cannot share credentials or cache with other jobs.
    with tempfile.TemporaryDirectory(prefix="finstack-validation-") as temp_home:
        os.environ["FINSTACK_HOME"] = temp_home
        os.environ["FINSTACK_POLICY"] = "permitted"

        try:
            import finstack as fs

            fs.configure(policy="permitted", FINSTACK_HOME=temp_home)
            report["version"] = getattr(fs, "__version__", "unknown")
            report["policy"] = "permitted"

            terms = fs.terms()
            if "status" not in terms.columns or "key" not in terms.columns:
                raise RuntimeError("Finstack terms() did not return expected source-policy columns")
            report["terms_status_counts"] = {
                str(key): int(value)
                for key, value in terms["status"].value_counts().to_dict().items()
            }

            # Dry-run the route planner first. It must expose only the
            # reviewed public sources as ready under policy='permitted'.
            macro_route = fs.route("macro", "wb:NY.GDP.MKTP.CD/IND")
            report["checks"]["macro_route"] = route_summary(
                macro_route, {"builtin:worldbank", "wbgapi"}
            )
            news_route = fs.route("news", query="Reserve Bank of India", country="IN", period="7d", n=20)
            report["checks"]["news_route"] = route_summary(
                news_route, {"feedparser", "gdeltdoc"}
            )

            # This financial-data route is inspection only. The script never
            # fetches from it: the current Finstack policy blocks website
            # scrapers, and no authorised Indian broker data key is supplied.
            try:
                company_route = fs.route("india_company_financials", "RELIANCE")
                company_rows = company_route.to_dict(orient="records")
                company_ready = [
                    str(row.get("source", ""))
                    for row in company_rows
                    if row.get("status") == "ready"
                ]
                # Fail closed: do not fetch Indian company financials if any
                # source is available only through restricted website scraping.
                if company_ready:
                    raise ValueError(
                        "Unexpected permitted-policy India fundamentals route(s): "
                        + ", ".join(company_ready)
                    )
                report["checks"]["company_financials_route_inspection"] = {
                    "routes": company_rows,
                    "ready_sources": company_ready,
                    "fetch_performed": False,
                    "conclusion": "No company-fundamentals source available under permitted-only policy.",
                }
            except Exception as exc:
                report["checks"]["company_financials_route_inspection"] = {
                    "fetch_performed": False,
                    "status": "route_not_available",
                    "error": f"{type(exc).__name__}: {exc}",
                }

            enforce_source_allowlist(["builtin:worldbank"])
            try:
                macro = fs.fetch(
                    "macro",
                    "wb:NY.GDP.MKTP.CD/IND",
                    start="2018-01-01",
                    sources=["wbgapi"],
                    refresh=True,
                    timeout=45,
                )
                summary = frame_summary(macro)
                report["checks"]["world_bank_india_gdp"] = {
                    "status": "success" if summary["rows"] else "empty",
                    **summary,
                }
                if summary["rows"] == 0:
                    report["warnings"].append("World Bank GDP query returned no rows.")
                    exit_code = 1
            except Exception as exc:
                report["checks"]["world_bank_india_gdp"] = {
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                }
                exit_code = 1

            for label, source in (("indian_rss", "feedparser"), ("gdelt", "gdeltdoc")):
                enforce_source_allowlist([source])
                try:
                    news = fs.fetch(
                        "news",
                        query="Reserve Bank of India",
                        country="IN",
                        period="7d",
                        n=25,
                        sources=[source],
                        refresh=True,
                        timeout=45,
                    )
                    summary = frame_summary(news)
                    report["checks"][label] = {
                        "status": "success" if summary["rows"] else "empty",
                        **summary,
                    }
                    if summary["rows"] == 0:
                        report["warnings"].append(f"{label} returned no articles.")
                except Exception as exc:
                    report["checks"][label] = {
                        "status": "failed",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                    report["warnings"].append(f"{label} failed; see diagnostic.")
        except Exception as exc:
            report["fatal_error"] = f"{type(exc).__name__}: {exc}"
            exit_code = 1

    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    REPORT_PATH.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
