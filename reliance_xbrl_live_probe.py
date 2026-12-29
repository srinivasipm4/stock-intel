"""One-shot read-only validation of an NSE iXBRL Web filing and exposed raw instance.

Exit status reports transport/metadata test status. If the NSE page exposes no
raw XML/XBRL instance, that is recorded as a validation blocker, not mislabeled
as parser success or hidden as a green raw-XBRL test.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlparse

import requests

from financial_facts import extract_xbrl_facts, validate_xbrl_result
from xbrl_source_probe import candidate_instance_links, has_inline_xbrl_markers

URL = (
    "https://nsearchives.nseindia.com/corporate/ixbrl/"
    "INTEGRATED_FILING_INDAS_207709_30102026213255_iXBRL_WEB.html"
)
EXPECTED_CIN = "L17110MH1973PLC019786"
MAX_INSTANCE_BYTES = 12 * 1024 * 1024
HEADERS = {
    "User-Agent": "IndianStockIntelligence/1.0 (+read-only NSE filing validation)"
}


def run_probe() -> dict:
    report = {
        "mode": "read_only_nse_reliance_ixbrl_probe",
        "source_url": URL,
        "expected_issuer_identifier": EXPECTED_CIN,
        "sheets_accessed": False,
        "telegram_accessed": False,
        "retried": False,
        "metadata_status": "failed",
        "raw_xbrl_status": "not_found",
        "candidate_instance_count": 0,
    }
    session = requests.Session()
    response = session.get(URL, headers=HEADERS, timeout=25)
    report["http_status"] = response.status_code
    response.raise_for_status()
    body = response.content
    if len(body) > MAX_INSTANCE_BYTES:
        raise RuntimeError("NSE HTML page exceeded the 12 MB safety limit")
    html = response.text
    lower = html.lower()
    metadata_checks = {
        "issuer": "RELIANCE INDUSTRIES LIMITED" in html.upper(),
        "symbol": "RELIANCE" in html.upper(),
        "isin": "INE002A01018" in html.upper(),
        "consolidated": "CONSOLIDATED" in html.upper(),
        "lakhs": "LAKHS" in html.upper(),
        "quarter_end": "30-09-2026" in html,
    }
    report["download_bytes"] = len(body)
    report["page_sha256"] = hashlib.sha256(body).hexdigest()
    report["metadata_checks"] = metadata_checks
    report["metadata_status"] = "passed" if all(metadata_checks.values()) else "failed"
    report["inline_marker_counts"] = {
        "ix_nonfraction": lower.count("ix:nonfraction"),
        "ix_nonnumeric": lower.count("ix:nonnumeric"),
        "xbrli_context": lower.count("xbrli:context"),
    }

    links = candidate_instance_links(html, URL)
    report["candidate_instance_count"] = len(links)
    report["candidate_instance_paths"] = [urlparse(link).path for link in links[:5]]

    for link in links[:3]:
        instance = session.get(link, headers=HEADERS, timeout=25)
        if instance.status_code != 200:
            continue
        if len(instance.content) > MAX_INSTANCE_BYTES:
            continue
        if not has_inline_xbrl_markers(instance.content):
            continue
        try:
            facts = extract_xbrl_facts(instance.content)
        except Exception as exc:
            report["raw_xbrl_status"] = "parser_error"
            report["raw_xbrl_error"] = type(exc).__name__
            continue
        ok, reason = validate_xbrl_result(facts, {EXPECTED_CIN})
        report["raw_xbrl_status"] = "passed" if ok else "failed_validation"
        report["raw_xbrl_validation_message"] = reason
        report["raw_xbrl_entity_ids"] = facts.get("entity_ids", [])
        report["raw_xbrl_context_count"] = len(facts.get("contexts", {}))
        report["raw_xbrl_numeric_fact_count"] = len(facts.get("facts", []))
        report["raw_xbrl_schema_ref_count"] = len(facts.get("schema_refs", []))
        report["raw_xbrl_unit_count"] = len(facts.get("units", {}))
        if ok:
            # Report only a small concept sample; no raw filing text or values.
            report["raw_xbrl_concept_sample"] = sorted({
                fact.get("concept", "") for fact in facts.get("facts", [])[:20]
            })[:20]
        break

    if report["raw_xbrl_status"] == "not_found":
        report["raw_xbrl_blocker"] = (
            "NSE page contains no inline-XBRL instance markers and exposes no "
            "same-host .xml/.xbrl link. A raw instance URL or file is required."
        )
    if report["metadata_status"] != "passed":
        raise RuntimeError("Reliance NSE filing metadata did not match expected issuer/period")
    return report


if __name__ == "__main__":
    result = run_probe()
    output = Path("reliance-xbrl-live-validation.json")
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    print("RELIANCE_METADATA_VALIDATION=" + result["metadata_status"].upper())
    print("RELIANCE_RAW_XBRL_VALIDATION=" + result["raw_xbrl_status"].upper())
