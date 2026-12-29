"""XBRL fact extraction, identity, period, scale and unit validation.

This module is deliberately read-only. It does not write financial values to
Google Sheets. Extracted facts remain unapproved until issuer identity,
period, unit, basis, taxonomy concept and reconciliation checks pass.
"""
from __future__ import annotations

import re
from html.entities import html5
from html.parser import HTMLParser
from io import BytesIO
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path


def _local_name(tag):
    return str(tag).split("}")[-1].split(":")[-1].lower()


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
    if negative_parentheses:
        value = -abs(value)
    if sign == "-":
        value = -abs(value)
    elif sign == "+":
        value = abs(value)
    elif sign:
        return None, "unsupported Inline XBRL sign attribute"
    return value, ""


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


def _normalise_html_named_entities(xml_bytes):
    """Convert HTML5 named entities to XML numeric references, preserving XML's five built-ins."""
    if isinstance(xml_bytes, str):
        xml_bytes = xml_bytes.encode("utf-8")
    xml_builtins = {"amp", "lt", "gt", "quot", "apos"}

    def replace_entity(match):
        name = match.group(1).decode("ascii")
        if name in xml_builtins:
            return match.group(0)
        value = html5.get(name + ";")
        if value is None:
            # Preserve unknown HTML text entities as literal text.
            return b"&amp;" + name.encode("ascii") + b";"
        return b"".join(
            ("&#" + str(ord(character)) + ";").encode("ascii")
            for character in value
        )

    xml_bytes = re.sub(rb"&([A-Za-z][A-Za-z0-9]+);", replace_entity, xml_bytes)
    # NSE's published iXBRL HTML includes a malformed legacy style attribute
    # such as <th background-color:lightgray;>; normalise it to valid XHTML.
    xml_bytes = re.sub(
        rb"<(th|td)\s+background-color:([^;>]+);>",
        rb'<\1 style="background-color:\2;">',
        xml_bytes,
        flags=re.IGNORECASE,
    )
    # NSE iXBRL HTML contains bare ampersands in ordinary text (for example,
    # "RF & Microwave Products"). Escape only ampersands that are not already
    # XML numeric/predefined references.
    return re.sub(
        rb"&(?!#(?:[0-9]+|[xX][0-9A-Fa-f]+);|amp;|lt;|gt;|quot;|apos;)",
        b"&amp;",
        xml_bytes,
    )


class _InlineHTMLTreeBuilder(HTMLParser):
    """Small stdlib HTML-to-ElementTree adapter for malformed exchange iXBRL pages."""

    _VOID_ELEMENTS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = ET.Element("html_document")
        self.stack = [self.root]
        self.namespace_map = {}

    def _append(self, element):
        self.stack[-1].append(element)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attributes = {
            str(key).lower(): (value or "")
            for key, value in attrs
            if key
        }
        for key, value in attributes.items():
            if key.startswith("xmlns:") and value:
                self.namespace_map[key.split(":", 1)[1]] = value

        # HTML implicitly closes a cell/row before opening the next one.
        if tag in {"td", "th"} and self.stack[-1].tag in {"td", "th"}:
            self.stack.pop()
        if tag == "tr" and self.stack[-1].tag == "tr":
            self.stack.pop()

        element = ET.Element(tag, attributes)
        self._append(element)
        if tag not in self._VOID_ELEMENTS:
            self.stack.append(element)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        attributes = {
            str(key).lower(): (value or "")
            for key, value in attrs
            if key
        }
        self._append(ET.Element(tag, attributes))

    def handle_endtag(self, tag):
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        if not data:
            return
        current = self.stack[-1]
        if len(current):
            child = current[-1]
            child.tail = (child.tail or "") + data
        else:
            current.text = (current.text or "") + data


def _parse_xbrl_document(xml_bytes):
    """Parse strict XBRL XML first, then recover malformed Inline XBRL HTML."""
    namespace_map = {}
    try:
        for _event, namespace in ET.iterparse(
            BytesIO(xml_bytes), events=("start-ns",)
        ):
            prefix, uri = namespace
            namespace_map[prefix or ""] = uri
        return ET.fromstring(xml_bytes), namespace_map
    except ET.ParseError:
        parser = _InlineHTMLTreeBuilder()
        parser.feed(xml_bytes.decode("utf-8", errors="replace"))
        parser.close()
        return parser.root, parser.namespace_map


def extract_xbrl_facts(xml_bytes):
    """Return numeric XBRL facts with QName, entity, context, dimensions and units."""
    xml_bytes = _normalise_html_named_entities(xml_bytes)
    root, namespace_map = _parse_xbrl_document(xml_bytes)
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
                elif child_name in {"startdate", "enddate", "instant"}:
                    period[child_name] = _text(child)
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
        numeric, normalization_error = _parse_numeric_value(
            raw,
            scale=_attribute_by_local_name(node, "scale"),
            sign=_attribute_by_local_name(node, "sign"),
        )
        if numeric is None:
            continue

        unit_ref = _attribute_by_local_name(node, "unitRef").strip()
        unit = units.get(unit_ref, {
            "measures": [],
            "is_divide": False,
            "numerator_measures": [],
            "denominator_measures": [],
        })
        if not unit_ref or not unit.get("measures"):
            normalization_error = "missing or unknown XBRL unitRef"
        concept_qname = _attribute_by_local_name(node, "name") or str(node.tag)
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
        })

    return {
        "entity_ids": sorted(entity_ids),
        "entity_records": entity_records,
        "contexts": contexts,
        "units": units,
        "schema_refs": sorted(set(schema_refs)),
        "facts": facts,
    }


def validate_xbrl_result(result, expected_entity_ids):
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

    facts = result.get("facts", [])
    if not facts:
        return False, "No numeric facts with valid contexts were extracted."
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
