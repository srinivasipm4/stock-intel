"""Safe extraction and validation primitives for NSE/BSE financial filings.

This module does not write to Google Sheets. It extracts source facts and
requires issuer identity and reporting-context validation before a caller can
consider a fact eligible for Financial_Data.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path


def _local_name(tag):
    return str(tag).split("}")[-1].lower()


def _text(node):
    return re.sub(r"\\s+", " ", "".join(node.itertext())).strip()


def extract_xbrl_facts(xml_bytes):
    """Return numeric XBRL facts with entity, period, dimensions and units."""
    root = ET.fromstring(xml_bytes)
    contexts = {}
    entity_ids = set()
    units = {}

    for node in root.iter():
        name = _local_name(node.tag)
        if name == "unit":
            unit_id = node.attrib.get("id", "").strip()
            measures = [_text(child) for child in node.iter()
                        if _local_name(child.tag) == "measure"]
            if unit_id:
                units[unit_id] = [value for value in measures if value]
        elif name == "context":
            context_id = node.attrib.get("id", "").strip()
            identifier = ""
            period = {}
            dimensions = []
            for child in node.iter():
                child_name = _local_name(child.tag)
                if child_name == "identifier":
                    identifier = _text(child)
                elif child_name in {"startdate", "enddate", "instant"}:
                    period[child_name] = _text(child)
                elif child_name == "explicitmember":
                    dimensions.append({
                        "dimension": child.attrib.get("dimension", ""),
                        "member": _text(child),
                    })
                elif child_name == "typedmember":
                    dimensions.append({
                        "dimension": child.attrib.get("dimension", ""),
                        "member": _text(child),
                    })
            if identifier:
                entity_ids.add(identifier)
            if context_id:
                contexts[context_id] = {
                    "entity": identifier, "period": period,
                    "dimensions": dimensions,
                }

    facts = []
    for node in root.iter():
        context_ref = node.attrib.get("contextRef", "").strip()
        if not context_ref or list(node):
            continue
        raw = _text(node)
        if not raw:
            continue
        numeric = raw.replace(",", "")
        if not re.fullmatch(r"[+-]?(?:\\d+(?:\\.\\d*)?|\\.\\d+)(?:[eE][+-]?\\d+)?", numeric):
            continue
        context = contexts.get(context_ref)
        if not context:
            continue
        unit_ref = node.attrib.get("unitRef", "").strip()
        facts.append({
            "concept": _local_name(node.tag),
            "value": numeric,
            "context_ref": context_ref,
            "entity": context["entity"],
            "period": context["period"],
            "dimensions": context["dimensions"],
            "unit_ref": unit_ref,
            "unit": units.get(unit_ref, []),
            "decimals": node.attrib.get("decimals", ""),
        })
    return {"entity_ids": sorted(entity_ids), "contexts": contexts,
            "units": units, "facts": facts}


def validate_xbrl_result(result, expected_entity_ids):
    """Require one exact expected issuer identity and usable contextual facts."""
    expected = {str(value).strip() for value in (expected_entity_ids or [])
                if str(value).strip()}
    actual = set(result.get("entity_ids", []))
    if not expected:
        return False, "No verified issuer identifier supplied."
    if len(actual) != 1:
        return False, "XBRL must identify exactly one reporting entity."
    if not actual.issubset(expected):
        return False, "XBRL entity identifier does not match the verified issuer."
    facts = result.get("facts", [])
    if not facts:
        return False, "No numeric facts with valid contexts were extracted."
    if any(not fact.get("period") for fact in facts):
        return False, "At least one extracted fact has no reporting period."
    return True, "Issuer identity and fact contexts validated."


def extract_pdf_text(pdf_path, max_pages=100):
    """Extract text for review; never infer or persist financial figures here."""
    import pdfplumber

    pages = []
    with pdfplumber.open(str(Path(pdf_path))) as pdf:
        for page in pdf.pages[:max(1, int(max_pages))]:
            pages.append(page.extract_text() or "")
    return "\n\n".join(pages).strip()
