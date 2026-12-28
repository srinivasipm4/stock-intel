"""Optional live-source smoke; direct NSE downloads require a permission reference."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
import re
from datetime import date, timedelta
import sys
import tempfile

from research_engine.source_catalog import download_nse_report, download_nse_daily_report
from research_engine.market_data import parse_bhavcopy_csv, parse_bhavcopy_zip
from research_engine.security_master import parse_security_master_csv
from research_engine.ownership_sources import make_nse_session, fetch_shareholding_filing_index, download_shareholding_xbrl
from research_engine.ownership import extract_shareholding_xbrl, reconcile_shareholding_summary
from research_engine.bse_security_master import build_exchange_identifier_crosswalk
from research_engine.issuer_matching import match_article_to_issuer
from research_engine.institutional_data import fetch_fii_dii_activity
from research_engine.macro_data import (
    fetch_public_csv, parse_amfi_nav_text, parse_public_csv,
    parse_public_excel, fetch_data_gov_in_resource,
)
from research_engine.news import (
    parse_rss_atom, fetch_rss_feed, fetch_bse_announcements_rss, fetch_bse_notices_rss,
    fetch_google_news_rss,
)
from research_engine.pdf_extract import (
    download_public_pdf, locate_statement_pages, extract_selected_pages,
    extract_statement_line_items,
)


def _assert_single_trade_date(rows: list[dict], expected: str, dataset: str) -> None:
    observed = {row.get("trade_date").isoformat() if row.get("trade_date") else None for row in rows}
    if observed != {expected}:
        raise RuntimeError(f"{dataset} trade-date mismatch: expected {expected}, observed {sorted(map(str, observed))[:5]}")


def _download_latest(dataset: str, start: date, lookback: int) -> dict:
    if dataset in {"sme_eod", "security_master"}:
        return download_nse_daily_report(dataset, start, lookback)
    failures = []
    for offset in range(lookback + 1):
        day = start - timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        try:
            return download_nse_report(dataset, day)
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            failures.append({"date": day.isoformat(), "status": status, "error": str(exc)[:180]})
            # Retry a dated report only when the exchange reports no file for
            # that date. Network failures, throttles and access denials stop.
            if status != 404:
                break
    raise RuntimeError(json.dumps({"dataset": dataset, "failures": failures[-5:]}))


def run(start: date, lookback: int) -> dict:
    report = {"as_of_search": start.isoformat(), "results": {}, "errors": {}, "skipped": {}}
    master_rows = []

    try:
        udiff = _download_latest("udiff_eod", start, lookback)
        rows = parse_bhavcopy_zip(udiff["content"], "NSE", udiff["url"])
        _assert_single_trade_date(rows, udiff["trade_date"], "UDiFF")
        symbols = {row["symbol"] for row in rows if row["symbol"]}
        target = {"GGBL", "TAC", "ORIANA"}
        target_rows = [row for row in rows if row.get("symbol") in target]
        target_by_symbol = {
            symbol: [
                {"series": row.get("series"), "isin": row.get("isin"),
                 "close": row.get("close"), "volume": row.get("volume")}
                for row in target_rows if row.get("symbol") == symbol
            ]
            for symbol in sorted(target)
        }
        valid_sme = {
            symbol for symbol, values in target_by_symbol.items()
            if len(values) == 1 and values[0]["series"] in {"SM", "ST"}
            and values[0]["isin"]
        }
        report["results"]["udiff_eod"] = {
            "trade_date": udiff["trade_date"], "rows": len(rows),
            "unique_symbols": len(symbols), "target_security_rows": target_by_symbol,
            "sme_symbols_verified": sorted(valid_sme),
            "sme_symbols_missing_or_ambiguous": sorted(target - valid_sme),
        }
        report["_udiff_sme_verified"] = sorted(valid_sme)
        if len(rows) < 1000:
            raise RuntimeError("UDiFF file returned implausibly few records")
        if valid_sme != target:
            raise RuntimeError("UDiFF did not verify every expected SME symbol as a unique SM/ST security")
    except Exception as exc:
        report["errors"]["udiff_eod"] = str(exc)[:1500]

    target = {"GGBL", "TAC", "ORIANA"}
    try:
        sme = _download_latest("sme_eod", start, lookback)
        rows = parse_bhavcopy_csv(sme["content"], "NSE", sme["url"])
        _assert_single_trade_date(rows, sme["trade_date"], "SME")
        symbols = {row["symbol"] for row in rows
                   if row["symbol"] and row.get("segment") == "SME"}
        missing = sorted(target - symbols)
        report["results"]["sme_eod"] = {
            "trade_date": sme["trade_date"], "rows": len(rows),
            "target_symbols_found": sorted(target & symbols),
            "target_symbols_missing": missing,
        }
        if missing:
            report["results"]["sme_eod"]["coverage_note"] = (
                "Dedicated SME report did not include all target symbols; "
                "UDiFF security identity is authoritative for the daily traded record."
            )
            if set(report.get("_udiff_sme_verified", [])) != target:
                raise RuntimeError("SME report and UDiFF together did not verify all expected SME symbols")
    except Exception as exc:
        # If a separate SME report is not published or discoverable, retain
        # the source gap while using verified SME rows from the official
        # UDiFF final. This is not reported as SME-file validation success.
        if (set(report.get("_udiff_sme_verified", [])) == target
                and isinstance(exc, FileNotFoundError)):
            report["results"]["sme_eod"] = {
                "status": "NOT_SEPARATELY_PUBLISHED_OR_LINK_NOT_DISCOVERED",
                "fallback": "UDiFF Common Bhavcopy Final",
                "trade_date": report["results"]["udiff_eod"]["trade_date"],
                "symbols_verified": sorted(target),
                "note": "Separate SME report not independently validated; UDiFF carries verified SME rows.",
            }
        else:
            report["errors"]["sme_eod"] = str(exc)[:1500]

    try:
        master = _download_latest("security_master", start, lookback)
        rows = parse_security_master_csv(
            master["content"], "NSE", date.fromisoformat(master["trade_date"])
        )
        master_rows = rows
        as_of = date.fromisoformat(master["trade_date"])
        by_symbol = {}
        for row in rows:
            if (row["symbol"] in target and row.get("segment") == "SME"
                    and row.get("isin") and row.get("observed_on") == as_of):
                # Parallel SM/ST rows with the same exchange instrument ID
                # and ISIN are series variants, not separate securities.
                identity = row["isin"]
                bucket = by_symbol.setdefault(row["symbol"], {})
                if identity not in bucket:
                    bucket[identity] = {
                        "symbol": row["symbol"], "instrument_id_variants": [],
                        "series_variants": [], "segment": row["segment"],
                        "isin": row["isin"], "effective_from": row["effective_from"],
                        "effective_to": row["effective_to"], "observed_on": row["observed_on"],
                    }
                instrument_id = row.get("scrip_code")
                if instrument_id and instrument_id not in bucket[identity]["instrument_id_variants"]:
                    bucket[identity]["instrument_id_variants"].append(instrument_id)
                series = row.get("series")
                if series and series not in bucket[identity]["series_variants"]:
                    bucket[identity]["series_variants"].append(series)
        active_records = {
            symbol: [dict(record, series_variants=sorted(record["series_variants"]))
                     for record in identities.values()]
            for symbol, identities in by_symbol.items()
        }
        invalid = {symbol: len(by_symbol.get(symbol, {}))
                   for symbol in sorted(target) if len(by_symbol.get(symbol, {})) != 1}
        first_row = next((row for row in rows if row.get("symbol") in target), rows[0] if rows else {})
        report["results"]["security_master"] = {
            "trade_date": master["trade_date"], "rows": len(rows),
            "header_fields": list(first_row.get("raw_fields", {}).keys()),
            "sample_fields": first_row.get("raw_fields", {}),
            "active_target_security_records": active_records,
            "invalid_identity_counts": invalid,
        }
        if invalid:
            report["results"]["security_master"]["coverage_note"] = (
                "This MII report variant did not expose every SME listing. "
                "Current EOD identity remains verified from UDiFF; retain MII as a cross-check only."
            )
            if set(report.get("_udiff_sme_verified", [])) != target:
                raise RuntimeError("MII master and UDiFF together did not verify all expected SME symbols")
    except Exception as exc:
        report["errors"]["security_master"] = str(exc)[:1500]

    try:
        full = _download_latest("full_bhavcopy", start, lookback)
        rows = parse_bhavcopy_csv(full["content"], "NSE", full["url"])
        _assert_single_trade_date(rows, full["trade_date"], "Full Bhavcopy")
        delivery_qty_rows = sum(row.get("delivery_qty") is not None for row in rows)
        delivery_pct_rows = sum(row.get("delivery_pct") is not None for row in rows)
        invalid_delivery_pct_rows = sum(
            row.get("delivery_pct") is not None
            and not 0 <= row["delivery_pct"] <= 100 for row in rows
        )
        report["results"]["full_bhavcopy"] = {
            "trade_date": full["trade_date"], "rows": len(rows),
            "delivery_qty_rows": delivery_qty_rows,
            "delivery_pct_rows": delivery_pct_rows,
            "invalid_delivery_pct_rows": invalid_delivery_pct_rows,
        }
        if not rows or not delivery_pct_rows or invalid_delivery_pct_rows:
            raise RuntimeError("Full Bhavcopy did not expose valid delivery fields")
    except Exception as exc:
        report["errors"]["full_bhavcopy"] = str(exc)[:1500]

    session = None
    try:
        session = make_nse_session()
        index = fetch_shareholding_filing_index("RELIANCE", segment="equities", session=session)
        latest = index.get("latest")
        if not latest:
            raise RuntimeError("NSE shareholding API returned no RELIANCE XBRL filing")
        raw_metadata = latest.get("raw_metadata") or {}
        expected_isin = str(raw_metadata.get("isin") or raw_metadata.get("ISIN") or "").strip()
        if not expected_isin:
            expected_isin = next((
                str(row.get("isin") or "").strip()
                for row in master_rows
                if row.get("symbol") == "RELIANCE" and row.get("segment") == "EQUITY"
                and row.get("isin")
            ), "")
        if not expected_isin:
            raise RuntimeError("No RELIANCE ISIN found in filing metadata or dated MII security master")
        xbrl_payload = download_shareholding_xbrl(latest, session=session)
        # The NSE-linked SHP XBRL uses the BSE scrip code as its entity ID.
        # This official NSE filing crosswalk supplies RELIANCE's BSE code and ISIN.
        entity_id_source_url = (
            "https://nsearchives.nseindia.com/corporate/ixbrl/"
            "INTEGRATED_FILING_GOVERNANCE_207621_30102026195907_iXBRL_WEB.html"
        )
        crosswalk = build_exchange_identifier_crosswalk(
            [{"symbol": "RELIANCE", "isin": expected_isin, "observed_on": latest["as_on_date"]}],
            [{"scrip_code": "500325", "symbol": "RELIANCE", "isin": "INE002A01018",
              "observed_on": "2026-09-30"}],
        )
        if crosswalk["status"] != "COMPLETE":
            raise RuntimeError("Official RELIANCE NSE/BSE ISIN crosswalk did not reconcile")
        expected_entity_id = crosswalk["matches"][0]["bse_entity_id_for_xbrl"]
        parsed = extract_shareholding_xbrl(xbrl_payload, {expected_entity_id})
        target_period = str(latest["as_on_date"])
        summary_reconciliation = reconcile_shareholding_summary(
            parsed["facts"], latest.get("raw_metadata", {}), target_period
        )
        shareholding_percentage_facts = [
            fact for fact in parsed["facts"]
            if fact.get("concept") == "shareholdingasapercentageoftotalnumberofshares"
            and fact.get("period", {}).get("instant") == target_period
        ]
        report["results"]["ownership_xbrl"] = {
            "symbol": "RELIANCE",
            "as_on_date": latest["as_on_date"],
            "submission_date": latest["submission_date"],
            "record_id": latest["record_id"],
            "expected_isin": expected_isin,
            "expected_entity_id": expected_entity_id,
            "entity_id_source_url": entity_id_source_url,
            "crosswalk_status": crosswalk["status"],
            "filing_metadata_fields": sorted(raw_metadata.keys()),
            "filing_summary_fields": {
                key: raw_metadata.get(key) for key in (
                    "pr_and_prgrp", "public_val", "promoterDematNotes",
                    "publicShareholdingNotes", "shareholdingPatternNotes",
                )
            },
            "byte_count": len(xbrl_payload),
            "entity_ids": parsed["entity_ids"],
            "identity_valid": parsed["identity_valid"],
            "fact_count": len(parsed["facts"]),
            "context_count": len(parsed["contexts"]),
            "percentage_fact_count": sum(bool(fact.get("is_percentage_concept_candidate")) for fact in parsed["facts"]),
            "grouped_shareholder_fact_count": sum(
                fact.get("shareholder_group_candidate") != "unclassified" for fact in parsed["facts"]
            ),
            "shareholder_group_counts": dict(Counter(
                fact.get("shareholder_group_candidate", "missing") for fact in parsed["facts"]
            )),
            "unclassified_percentage_fact_count": sum(
                bool(fact.get("is_percentage_concept_candidate"))
                and fact.get("shareholder_group_candidate") == "unclassified"
                for fact in parsed["facts"]
            ),
            "unclassified_percentage_dimension_counts": dict(Counter(
                dimension.get("member", "")
                for fact in parsed["facts"]
                if fact.get("is_percentage_concept_candidate")
                and fact.get("shareholder_group_candidate") == "unclassified"
                for dimension in fact.get("dimensions", [])
            )),
            "sample_percentage_facts": [
                {key: fact.get(key) for key in (
                    "concept", "raw_value", "context_ref", "period", "unit_ref",
                    "unit", "dimensions", "shareholder_group_candidate",
                )}
                for fact in parsed["facts"] if fact.get("is_percentage_concept_candidate")
            ][:5],
            "sample_unclassified_percentage_facts": [
                {key: fact.get(key) for key in (
                    "concept", "raw_value", "context_ref", "period", "unit_ref",
                    "unit", "dimensions",
                )}
                for fact in parsed["facts"]
                if fact.get("is_percentage_concept_candidate")
                and fact.get("shareholder_group_candidate") == "unclassified"
            ][:10],
            "target_period_shareholding_facts": [
                {key: fact.get(key) for key in (
                    "concept", "raw_value", "context_ref", "period", "unit",
                    "dimensions", "shareholder_group_candidate",
                )}
                for fact in shareholding_percentage_facts
            ],
            "summary_reconciliation": summary_reconciliation,
            "eligible_for_ownership_scoring": parsed["eligible_for_ownership_scoring"],
            "scoring_blockers": parsed["scoring_blockers"],
            "xml_preview": xbrl_payload[:500].decode("utf-8", errors="replace"),
        }
        if not parsed["identity_valid"] or not parsed["facts"]:
            raise RuntimeError(
                "Downloaded RELIANCE XBRL failed issuer or fact validation: "
                f"identity_valid={parsed['identity_valid']}, "
                f"facts={len(parsed['facts'])}, contexts={len(parsed['contexts'])}, "
                f"entity_ids={parsed['entity_ids']}, expected_entity_id={expected_entity_id}, "
                f"expected_isin={expected_isin}"
            )
    except Exception as exc:
        report["errors"]["ownership_xbrl"] = str(exc)[:1500]
    finally:
        if session is not None:
            session.close()

    try:
        feed = fetch_rss_feed(
            "https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml",
            "NSE Financial Results",
        )
        report["results"]["nse_rss"] = {
            "entries": len(feed["entries"]),
            "bozo": feed["bozo"],
            "sample_headline": feed["entries"][0]["title"] if feed["entries"] else None,
        }
        if not feed["entries"]:
            raise RuntimeError("NSE Financial Results RSS returned no parseable entries")
    except Exception as exc:
        report["errors"]["nse_rss"] = str(exc)[:1500]

    for key, fetcher in (
        ("bse_announcements_rss", fetch_bse_announcements_rss),
        ("bse_notices_rss", fetch_bse_notices_rss),
        ("google_news_rss", lambda: fetch_google_news_rss("Reliance Industries", recency="7d")),
    ):
        try:
            feed = fetcher()
            report["results"][key] = {
                "entries": len(feed["entries"]),
                "bozo": feed["bozo"],
                "byte_count": feed.get("byte_count"),
                "sample_headline": feed["entries"][0]["title"] if feed["entries"] else None,
                "sample_summary": feed["entries"][0].get("summary", "")[:500] if feed["entries"] else None,
                "feed_url": feed.get("feed_url"),
            }
            if key == "google_news_rss":
                issuer = {
                    "CODE": "NSE:RELIANCE",
                    "COMPANY": "Reliance Industries Limited",
                    "ALIASES": ["Reliance Industries", "RIL"],
                    "ISIN": "INE002A01018",
                }
                match_results = [
                    match_article_to_issuer(article, [issuer]) for article in feed["entries"]
                ]
                report["results"][key]["issuer_match_status_counts"] = dict(
                    Counter(result["status"] for result in match_results)
                )
                report["results"][key]["sample_match_statuses"] = [
                    {"headline": article.get("title"), "status": result["status"],
                     "method": result["method"]}
                    for article, result in zip(feed["entries"][:5], match_results[:5])
                ]
            if feed["bozo"] or not feed["entries"]:
                raise RuntimeError(f"{key} returned no valid RSS/Atom entries")
        except Exception as exc:
            report["errors"][key] = str(exc)[:1500]

    try:
        nav_payload = fetch_public_csv("https://portal.amfiindia.com/spages/NAVAll.txt")
        nav = parse_amfi_nav_text(nav_payload)
        if nav["row_count"] == 0:
            raise RuntimeError("AMFI NAV export contained no parseable scheme rows")
        report["results"]["amfi_nav"] = {
            "rows": nav["row_count"],
            "data_type": nav["data_type"],
            "sample_scheme": nav["rows"][0]["scheme_name"],
            "sample_date": nav["rows"][0]["date"],
        }
    except Exception as exc:
        report["errors"]["amfi_nav"] = str(exc)[:1500]

    rbi_url = os.getenv("RBI_DBIE_EXPORT_URL", "").strip()
    if rbi_url:
        try:
            rbi_payload = fetch_public_csv(rbi_url)
            if rbi_url.lower().split("?", 1)[0].endswith((".xls", ".xlsx")):
                rbi = parse_public_excel(rbi_payload, "RBI DBIE")
            else:
                rbi = parse_public_csv(rbi_payload, "RBI DBIE")
            report["results"]["rbi_dbie"] = {
                "rows": rbi["row_count"],
                "columns": rbi["columns"],
                "sample_fields": sorted(rbi["rows"][0].keys()) if rbi.get("rows") else [],
            }
        except Exception as exc:
            report["errors"]["rbi_dbie"] = str(exc)[:1500]
    else:
        report["skipped"]["rbi_dbie"] = "RBI_DBIE_EXPORT_URL is not configured"

    data_gov_url = os.getenv("DATA_GOV_IN_RESOURCE_URL", "").strip()
    data_gov_key = os.getenv("DATA_GOV_IN_API_KEY", "").strip()
    if data_gov_url and data_gov_key:
        try:
            data_gov = fetch_data_gov_in_resource(data_gov_url, data_gov_key, limit=100)
            report["results"]["data_gov_in"] = {
                "count": data_gov.get("count"),
                "total": data_gov.get("total"),
                "sample_fields": sorted(data_gov["records"][0].keys()) if data_gov.get("records") else [],
            }
        except Exception as exc:
            report["errors"]["data_gov_in"] = str(exc)[:1500]
    else:
        report["skipped"]["data_gov_in"] = "DATA_GOV_IN_RESOURCE_URL and DATA_GOV_IN_API_KEY are not configured"

    flow_session = None
    try:
        flow_session = make_nse_session()
        flow = fetch_fii_dii_activity(session=flow_session)
        report["results"]["fii_dii"] = {
            "date": flow["date"],
            "categories_present": flow["categories_present"],
            "complete_categories": flow["complete_categories"],
            "all_net_values_reconcile": flow["all_net_values_reconcile"],
            "finality": flow["finality"],
            "market_level_only": flow["market_level_only"],
            "stock_specific": flow["stock_specific"],
            "scope": flow["rows"][0]["scope"],
            "scope_verified": flow["rows"][0]["scope_verified"],
            "scope_note": flow["scope_note"],
            "source_note": flow["source_note"],
            "rows": flow["rows"],
        }
    except Exception as exc:
        report["errors"]["fii_dii"] = str(exc)[:1500]
    finally:
        if flow_session is not None:
            flow_session.close()

    report.pop("_udiff_sme_verified", None)
    try:
        pdf_url = "https://www.ril.com/ar2025-26/RIL_IAR%202026.pdf"
        downloaded = download_public_pdf(pdf_url, {"www.ril.com"}, timeout=60, max_bytes=30_000_000)
        with tempfile.NamedTemporaryFile(suffix=".pdf") as temp_pdf:
            temp_pdf.write(downloaded["content"])
            temp_pdf.flush()
            located = locate_statement_pages(temp_pdf.name, pages_to_scan=200)
            matches = located["matches"]
            selected_numbers = []
            for key in (
                "consolidated_profit_and_loss",
                "consolidated_balance_sheet",
                "consolidated_cash_flow",
            ):
                if matches.get(key):
                    selected_numbers.append(matches[key][0])
            extracted = extract_selected_pages(temp_pdf.name, selected_numbers)
            extracted_text = {page["page"]: page["text"] for page in extracted["pages"]}
        required_terms = {
            "profit_and_loss": "Revenue from operations",
            "balance_sheet": "Total Assets",
            # Require independent operating, investing and cash-movement
            # evidence from the consolidated cash-flow statement, rather
            # than accepting a single generic cash-flow phrase.
            "cash_flow_operating": "Net Cash Flow from Operating Activities",
            "cash_flow_investing": "Net Cash Used in Investing Activities",
            "cash_flow_net_change": "Net Increase in Cash and Cash Equivalents",
        }
        combined_text = "\\n".join(extracted_text.values())
        missing_terms = [term for term in required_terms.values() if term.lower() not in combined_text.lower()]
        required_cash_flow_values = {
            "operating_cash_flow_fy2026_inr_crore": "1,92,113",
            "investing_cash_flow_fy2026_inr_crore": "(1,01,089)",
            "financing_cash_flow_fy2026_inr_crore": "(51,549)",
            "net_increase_cash_fy2026_inr_crore": "39,475",
        }
        missing_cash_flow_values = [
            key for key, value in required_cash_flow_values.items()
            if value not in combined_text
        ]
        cash_flow_page_number = matches.get("consolidated_cash_flow", [None])[0]
        cash_flow_page_text = extracted_text.get(cash_flow_page_number, "")
        cash_flow_line_items = extract_statement_line_items(
            cash_flow_page_text,
            {
                "operating_cash_flow": r"net cash flow from operating activities",
                "investing_cash_flow": r"net cash used in investing activities",
                "financing_cash_flow": r"net cash flow from.*financing activities",
                "net_increase_cash": r"net increase in cash and cash equivalents",
            },
        )
        expected_cash_flow_values = {
            "operating_cash_flow": (192113.0, 178703.0),
            "investing_cash_flow": (-101089.0, -137535.0),
            "financing_cash_flow": (-51549.0, -31891.0),
            "net_increase_cash": (39475.0, 9277.0),
        }
        mismatched_cash_flow_values = [
            key for key, expected in expected_cash_flow_values.items()
            if (
                cash_flow_line_items["items"].get(key, {}).get("current_value") != expected[0]
                or cash_flow_line_items["items"].get(key, {}).get("comparative_value") != expected[1]
            )
        ]
        cash_flow_unit_found = bool(re.search(r"\bin crore\b", cash_flow_page_text, re.I))
        report["results"]["pdf_financial_statement"] = {
            "source_url": downloaded["url"],
            "byte_count": downloaded["byte_count"],
            "page_count_scanned": located["page_count_scanned"],
            "statement_page_matches": matches,
            "statement_heading_matches": located.get("heading_matches", {}),
            "statement_evidence_candidates": located.get("evidence_candidates", {}),
            "selected_pages": selected_numbers,
            "required_terms_found": [term for term in required_terms.values()
                                     if term.lower() in combined_text.lower()],
            "missing_required_terms": missing_terms,
            "cash_flow_numeric_markers_found": [
                key for key, value in required_cash_flow_values.items()
                if value in combined_text
            ],
            "missing_cash_flow_numeric_markers": missing_cash_flow_values,
            "cash_flow_line_items": cash_flow_line_items,
            "cash_flow_value_mismatches": mismatched_cash_flow_values,
            "cash_flow_unit_detected": cash_flow_unit_found,
            "cash_flow_extracted_rows": [
                line.strip() for line in combined_text.splitlines()
                if re.search(r"(operating activities|investing activities|financing activities|increase in cash and cash equivalents)", line, re.I)
            ],
        }
        if (
            missing_terms or missing_cash_flow_values or mismatched_cash_flow_values
            or not cash_flow_unit_found or cash_flow_line_items["status"] != "complete"
            or len(selected_numbers) < 3
        ):
            raise RuntimeError(
                "RIL annual-report PDF extraction incomplete: "
                f"missing_terms={missing_terms}, "
                f"missing_cash_flow_values={missing_cash_flow_values}, "
                f"mismatched_cash_flow_values={mismatched_cash_flow_values}, "
                f"cash_flow_unit_found={cash_flow_unit_found}, "
                f"line_item_status={cash_flow_line_items['status']}"
            )
    except Exception as exc:
        report["errors"]["pdf_financial_statement"] = str(exc)[:1500]

    if not os.getenv("NSE_AUTOMATION_PERMISSION_REFERENCE", "").strip():
        for key in (
            "udiff_eod", "sme_eod", "security_master", "full_bhavcopy",
            "ownership_xbrl", "fii_dii",
        ):
            if (
                key in report["errors"]
                and "NSE direct automated collection is disabled by default"
                in report["errors"][key]
            ):
                report["skipped"][key] = report["errors"].pop(key)
        report["skipped"]["nse_direct_exchange_downloads"] = (
            "Skipped: NSE direct automated collection requires express written permission. "
            "Local official-file parsers remain available."
        )
    report["status"] = (
        "PASS_WITH_SKIPS" if not report["errors"] and report["skipped"]
        else "PASS" if not report["errors"]
        else "PARTIAL_OR_FAILED"
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--lookback-days", type=int, default=10)
    args = parser.parse_args()
    result = run(date.fromisoformat(args.date), args.lookback_days)
    print("LIVE_NSE_SMOKE_RESULT=" + json.dumps(result, default=str, sort_keys=True))
    if result["status"] != "PASS":
        print("Live NSE validation did not pass all datasets.", file=sys.stderr)
        sys.exit(1)
