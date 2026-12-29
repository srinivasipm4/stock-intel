"""XBRL fact extraction, identity, period, scale and unit validation.

This module is deliberately read-only. It does not write financial values to
Google Sheets. Extracted facts remain unapproved until issuer identity,
period, unit, basis, taxonomy concept and reconciliation checks pass.
"""
from __future__ import annotations

import re
from io import BytesIO
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path


# SEBI Integrated Filing tags ScripCode as numeric-looking text, not an
# XBRL monetary/measure fact. Keep it in text metadata, not the numeric facts.
NON_NUMERIC_IDENTIFIER_CONCEPTS = {"scripcode"}


def _local_name(tag):
    return str(tag).split("}")[-1].lower()


def _namespace(tag):
    value = str(tag)
    if value.startswith("{") and "}" in value:
        return value[1:].split("}", 1)[0]
    return ""


def _text(node):
    return re.sub(r"\s+", " ", "".join(node.itertext())).strip()


def _attribute_by_local_name(node, name):
    wanted = str(name).lower()
    for key, value in node.attrib.items():
        if _local_name(key) == wanted:
            return value
    return ""


def _valid_iso_date(value):
    try:
        date.fromisoformat(str(value))
        return True
    except (TypeError, ValueError):
        return False


def classify_period(period):
    """Classify an XBRL instant or duration without assuming an accounting basis."""
    period = period or {}
    if period.get("instant"):
        return "INSTANT" if _valid_iso_date(period["instant"]) else "INVALID"
    start = period.get("startdate")
    end = period.get("enddate")
    if not start and not end:
        return "FOREVER"
    if not start or not end or not _valid_iso_date(start) or not _valid_iso_date(end):
        return "INVALID"
    start_date = date.fromisoformat(start)
    end_date = date.fromisoformat(end)
    if start_date > end_date:
        return "INVALID"
    # Month-number differences alone misclassify partial periods (for example,
    # 15 April to 30 June). Classify by inclusive elapsed days instead.
    days = (end_date - start_date).days + 1
    if 80 <= days <= 100:
        return "THREE_MONTH_DURATION"
    if 160 <= days <= 200:
        return "SIX_MONTH_DURATION"
    if 250 <= days <= 290:
        return "NINE_MONTH_DURATION"
    if 330 <= days <= 380:
        return "TWELVE_MONTH_DURATION"
    return "OTHER_DURATION"


def _parse_numeric_value(raw_value, scale="", sign=""):
    """Apply Inline XBRL scale/sign when supplied; decimals is intentionally not a scale."""
    cleaned = str(raw_value or "").strip()
    if not cleaned:
        return None, "empty numeric value"
    cleaned = cleaned.replace(",", "").replace("−", "-").replace("–", "-").replace("\u00a0", "")
    negative_parentheses = cleaned.startswith("(") and cleaned.endswith(")")
    if negative_parentheses:
        cleaned = cleaned[1:-1].strip()
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None, "not a decimal numeric fact"

    scale_value = 0
    if scale not in (None, ""):
        try:
            scale_value = int(scale)
        except (TypeError, ValueError):
            return None, "invalid Inline XBRL scale attribute"
        if abs(scale_value) > 24:
            return None, "scale attribute outside supported safety range"

    value = value.scaleb(scale_value)
    if not value.is_finite():
        return None, "numeric fact is not finite"
    if negative_parentheses:
        value = -abs(value)
    if sign == "-":
        value = -abs(value)
    elif sign == "+":
        value = abs(value)
    elif sign:
        return None, "unsupported Inline XBRL sign attribute"
    return value, ""


def _parse_fraction_value(node):
    """Normalize an XBRL fraction without concatenating numerator and denominator."""
    numerators = [child for child in node.iter() if _local_name(child.tag) == "numerator"]
    denominators = [child for child in node.iter() if _local_name(child.tag) == "denominator"]
    if len(numerators) != 1 or len(denominators) != 1:
        return None, "", "", "fraction must contain exactly one numerator and denominator"
    numerator, numerator_error = _parse_numeric_value(_text(numerators[0]))
    denominator, denominator_error = _parse_numeric_value(_text(denominators[0]))
    if numerator_error or denominator_error or numerator is None or denominator is None:
        return None, "", "", "fraction numerator or denominator is invalid"
    if denominator == 0:
        return None, format(numerator, "f"), "0", "fraction denominator cannot be zero"
    value = numerator / denominator
    if not value.is_finite():
        return None, format(numerator, "f"), format(denominator, "f"), "fraction result is not finite"
    return value, format(numerator, "f"), format(denominator, "f"), ""


def _unit_details(unit_node):
    measures = [
        _text(child)
        for child in unit_node.iter()
        if _local_name(child.tag) == "measure"
    ]
    measures = [measure for measure in measures if measure]
    divide = next(
        (child for child in unit_node.iter() if _local_name(child.tag) == "divide"),
        None,
    )
    numerator = []
    denominator = []
    if divide is not None:
        for child in divide.iter():
            name = _local_name(child.tag)
            if name == "unitnumerator":
                numerator = [
                    _text(node) for node in child.iter()
                    if _local_name(node.tag) == "measure" and _text(node)
                ]
            elif name == "unitdenominator":
                denominator = [
                    _text(node) for node in child.iter()
                    if _local_name(node.tag) == "measure" and _text(node)
                ]
    return {
        "measures": measures,
        "is_divide": divide is not None,
        "numerator_measures": numerator,
        "denominator_measures": denominator,
    }


def extract_xbrl_facts(xml_bytes):
    """Return numeric XBRL facts with QName, entity, context, dimensions and units."""
    namespace_map = {}
    for _event, namespace in ET.iterparse(BytesIO(xml_bytes), events=("start-ns",)):
        prefix, uri = namespace
        namespace_map[prefix or ""] = uri

    root = ET.fromstring(xml_bytes)
    contexts = {}
    entity_ids = set()
    entity_records = []
    units = {}
    schema_refs = []

    for node in root.iter():
        name = _local_name(node.tag)
        if name == "schemaref":
            href = _attribute_by_local_name(node, "href")
            if href:
                schema_refs.append(href)
        elif name == "unit":
            unit_id = node.attrib.get("id", "").strip()
            if unit_id:
                units[unit_id] = _unit_details(node)
        elif name == "context":
            context_id = node.attrib.get("id", "").strip()
            identifier = ""
            identifier_scheme = ""
            period = {}
            dimensions = []
            for child in node.iter():
                child_name = _local_name(child.tag)
                if child_name == "identifier":
                    identifier = _text(child)
                    identifier_scheme = _attribute_by_local_name(child, "scheme")
                elif child_name == "explicitmember":
                    dimensions.append({
                        "dimension": _attribute_by_local_name(child, "dimension"),
                        "member": _text(child),
                        "member_qname": str(child.tag),
                        "kind": "explicit",
                    })
                elif child_name == "typedmember":
                    dimensions.append({
                        "dimension": _attribute_by_local_name(child, "dimension"),
                        "member": _text(child),
                        "member_qname": str(child.tag),
                        "kind": "typed",
                    })
            # Only direct children of xbrli:period define the reporting period.
            # Typed dimensions may contain fields named startDate/endDate.
            period_node = next(
                (child for child in node if _local_name(child.tag) == "period"),
                None,
            )
            if period_node is not None:
                for period_child in period_node:
                    period_name = _local_name(period_child.tag)
                    if period_name in {"startdate", "enddate", "instant"}:
                        period[period_name] = _text(period_child)
            if identifier:
                entity_ids.add(identifier)
                entity_records.append({
                    "identifier": identifier,
                    "scheme": identifier_scheme,
                })
            if context_id:
                contexts[context_id] = {
                    "entity": identifier,
                    "entity_scheme": identifier_scheme,
                    "period": period,
                    "period_type": (
                        "instant" if period.get("instant")
                        else "duration" if period.get("startdate") or period.get("enddate")
                        else "forever"
                    ),
                    "period_class": classify_period(period),
                    "dimensions": dimensions,
                }

    facts = []
    text_facts = []
    for node in root.iter():
        context_ref = _attribute_by_local_name(node, "contextRef").strip()
        if not context_ref:
            continue
        context = contexts.get(context_ref)
        if not context:
            continue
        if str(_attribute_by_local_name(node, "nil")).lower() in {"true", "1"}:
            continue

        raw = _text(node)
        concept_qname = _attribute_by_local_name(node, "name") or str(node.tag)
        concept_local_name = _local_name(node.tag)
        unit_ref = _attribute_by_local_name(node, "unitRef").strip()

        # Text metadata may look numeric (SEBI ScripCode is the canonical
        # example) but is not a monetary quantity and must not require unitRef.
        if not unit_ref and concept_local_name in NON_NUMERIC_IDENTIFIER_CONCEPTS:
            text_facts.append({
                "concept": concept_local_name,
                "concept_qname": concept_qname,
                "namespace": _namespace(node.tag),
                "value": raw,
                "context_ref": context_ref,
                "entity": context["entity"],
                "entity_scheme": context["entity_scheme"],
                "period": context["period"],
                "dimensions": context["dimensions"],
            })
            continue

        fraction_numerator = ""
        fraction_denominator = ""
        if concept_local_name == "fraction":
            numeric, fraction_numerator, fraction_denominator, normalization_error = (
                _parse_fraction_value(node)
            )
            if fraction_numerator and fraction_denominator:
                raw = f"{fraction_numerator}/{fraction_denominator}"
        else:
            numeric, normalization_error = _parse_numeric_value(
                raw,
                scale=_attribute_by_local_name(node, "scale"),
                sign=_attribute_by_local_name(node, "sign"),
            )
        if numeric is None:
            # Preserve bounded nonnumeric metadata for issuer, basis and
            # presentation checks. Do not retain long explanatory text blocks.
            if not unit_ref and raw and len(raw) <= 2000:
                text_facts.append({
                    "concept": concept_local_name,
                    "concept_qname": concept_qname,
                    "namespace": _namespace(node.tag),
                    "value": raw,
                    "context_ref": context_ref,
                    "entity": context["entity"],
                    "entity_scheme": context["entity_scheme"],
                    "period": context["period"],
                    "dimensions": context["dimensions"],
                })
            continue

        unit = units.get(unit_ref, {
            "measures": [],
            "is_divide": False,
            "numerator_measures": [],
            "denominator_measures": [],
        })
        if not unit_ref or not unit.get("measures"):
            normalization_error = "missing or unknown XBRL unitRef"
        if ":" in concept_qname and not concept_qname.startswith("{"):
            concept_prefix, concept_local = concept_qname.split(":", 1)
            concept_namespace = namespace_map.get(concept_prefix, "")
            concept = concept_local.lower()
        else:
            concept_namespace = _namespace(concept_qname) or _namespace(node.tag)
            concept = _local_name(concept_qname)
        facts.append({
            "concept": concept,
            "concept_qname": concept_qname,
            "namespace": concept_namespace,
            "is_inline_fact": _local_name(node.tag) in {"nonfraction", "fraction"},
            "value": raw,
            "normalized_value": format(numeric, "f"),
            "normalization_error": normalization_error,
            "context_ref": context_ref,
            "entity": context["entity"],
            "entity_scheme": context["entity_scheme"],
            "period": context["period"],
            "period_type": context["period_type"],
            "period_class": context["period_class"],
            "dimensions": context["dimensions"],
            "is_dimensioned": bool(context["dimensions"]),
            "unit_ref": unit_ref,
            "unit": list(unit.get("measures", [])),
            "unit_is_divide": bool(unit.get("is_divide", False)),
            "unit_numerator": list(unit.get("numerator_measures", [])),
            "unit_denominator": list(unit.get("denominator_measures", [])),
            "scale": _attribute_by_local_name(node, "scale"),
            "sign": _attribute_by_local_name(node, "sign"),
            "decimals": _attribute_by_local_name(node, "decimals"),
            "precision": _attribute_by_local_name(node, "precision"),
            "fraction_numerator": fraction_numerator,
            "fraction_denominator": fraction_denominator,
        })

    return {
        "entity_ids": sorted(entity_ids),
        "entity_records": entity_records,
        "contexts": contexts,
        "units": units,
        "schema_refs": sorted(set(schema_refs)),
        "facts": facts,
        "text_facts": text_facts,
    }


def validate_xbrl_result(
    result,
    expected_entity_ids,
    expected_entity_schemes=None,
    expected_metadata=None,
    expected_period=None,
    expected_schema_refs=None,
):
    """Require one exact expected issuer identity and valid reporting contexts."""
    expected = {
        str(value).strip()
        for value in (expected_entity_ids or [])
        if str(value).strip()
    }
    actual = set(result.get("entity_ids", []))
    if not expected:
        return False, "No verified issuer identifier supplied."
    if len(actual) != 1:
        return False, "XBRL must identify exactly one reporting entity."
    if actual != actual.intersection(expected):
        return False, "XBRL entity identifier does not match the verified issuer."

    if expected_entity_schemes:
        allowed_schemes = {
            str(value).strip()
            for value in expected_entity_schemes
            if str(value).strip()
        }
        facts_for_identity_check = result.get("facts", [])
        if any(not str(fact.get("entity") or "").strip() for fact in facts_for_identity_check):
            return False, "At least one financial fact context has no reporting entity identifier."
        if any(not str(fact.get("entity_scheme") or "").strip() for fact in facts_for_identity_check):
            return False, "At least one financial fact context has no entity identifier scheme."
        actual_schemes = {
            str(record.get("scheme") or "").strip()
            for record in result.get("entity_records", [])
            if str(record.get("scheme") or "").strip()
        }
        fact_schemes = {
            str(fact.get("entity_scheme") or "").strip()
            for fact in result.get("facts", [])
        }
        if (
            len(actual_schemes) != 1
            or not actual_schemes.issubset(allowed_schemes)
            or not fact_schemes.issubset(allowed_schemes)
        ):
            return False, "XBRL entity identifier scheme does not match the verified issuer master."

    if expected_schema_refs:
        allowed_schema_refs = {
            str(value).strip()
            for value in expected_schema_refs
            if str(value).strip()
        }
        actual_schema_refs = {
            str(value).strip()
            for value in result.get("schema_refs", [])
            if str(value).strip()
        }
        if not actual_schema_refs or not actual_schema_refs.issubset(allowed_schema_refs):
            return False, "XBRL schema reference does not match the verified taxonomy."

    if expected_metadata:
        text_facts = result.get("text_facts", [])
        for concept_name, expected_value in expected_metadata.items():
            expected_text = str(expected_value).strip().casefold()
            actual_values = {
                str(item.get("value") or "").strip().casefold()
                for item in text_facts
                if str(item.get("concept") or "").casefold() == str(concept_name).casefold()
            }
            if expected_text not in actual_values:
                return False, f"XBRL filing metadata mismatch for {concept_name}."

    facts = result.get("facts", [])
    if not facts:
        return False, "No numeric facts with valid contexts were extracted."
    for fact in facts:
        if not str(fact.get("entity") or "").strip():
            return False, "At least one financial fact context has no reporting entity identifier."
        if expected_entity_schemes and not str(fact.get("entity_scheme") or "").strip():
            return False, "At least one financial fact context has no entity identifier scheme."
    if expected_period:
        expected_period_lower = {
            str(key).lower(): str(value)
            for key, value in expected_period.items()
        }
        matching_period = False
        for fact in facts:
            period = fact.get("period") or {}
            if all(period.get(key) == value for key, value in expected_period_lower.items()):
                matching_period = True
                break
        if not matching_period:
            return False, "XBRL facts do not contain the expected reporting period."

    for fact in facts:
        period = fact.get("period") or {}
        if fact.get("period_class") == "INVALID":
            return False, "At least one extracted fact has an invalid reporting period."
        if fact.get("period_type") == "duration":
            if not period.get("startdate") or not period.get("enddate"):
                return False, "A duration fact is missing its start or end date."
        elif fact.get("period_type") == "instant":
            if not period.get("instant"):
                return False, "An instant fact is missing its reporting date."
        else:
            return False, "A numeric financial fact has no usable instant/duration context."
        if fact.get("normalization_error"):
            return False, "At least one numeric fact has an invalid scale/sign/value."
    return True, "Issuer identity and fact contexts validated."


def extract_pdf_text(pdf_path, max_pages=100):
    """Extract text for review; never infer or persist financial figures here."""
    import pdfplumber

    pages = []
    with pdfplumber.open(str(Path(pdf_path))) as pdf:
        for page in pdf.pages[:max(1, int(max_pages))]:
            pages.append(page.extract_text() or "")
    return "\n\n".join(pages).strip()
