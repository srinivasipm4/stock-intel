"""Conservative extraction of shareholding XBRL facts without guessing units."""
from __future__ import annotations

from lxml import etree
import re


def local_name(tag: str) -> str:
    return str(tag).split("}")[-1].lower()


def _normal(value: str) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value or ""))
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def shareholder_group(concept: str, dimensions: list[dict]) -> str:
    text = " ".join([concept] + [d.get("member", "") for d in dimensions])
    value = _normal(text)
    if "promoter" in value:
        return "promoter_promoter_group"
    if any(term in value for term in ("foreign portfolio", "fii", "fpi")):
        return "foreign_institutional"
    if "foreign direct investment" in value:
        return "foreign_direct_investment_candidate"
    if "foreign national" in value:
        return "foreign_nationals_candidate"
    if any(term in value for term in ("mutual fund", "uti")):
        return "mutual_funds"
    if any(term in value for term in ("domestic institutional", "domestic institution", "dii")):
        return "domestic_institutional"
    if any(term in value for term in ("alternative investment fund", "provident fund", "pension fund")):
        return "domestic_institutional_candidate"
    if any(term in value for term in ("insurance", "financial institution", "bank", "nbfc")):
        return "domestic_institutional_candidate"
    if "sovereign wealth fund" in value:
        return "sovereign_wealth_funds_candidate"
    if any(term in value for term in ("non resident indian", "nonresident indian", "nri")):
        return "non_resident_indian_candidate"
    if "other indian shareholders" in value or "others indian shareholders" in value:
        return "other_indian_shareholders_candidate"
    if "bodies corporate" in value:
        return "bodies_corporate_candidate"
    if "associate companies" in value or "subsidiaries" in value:
        return "associate_and_subsidiary_companies_candidate"
    if "director" in value and "relative" in value:
        return "directors_and_relatives_candidate"
    if "key managerial personnel" in value:
        return "key_managerial_personnel_candidate"
    if any(term in value for term in ("central government", "state government", "governments", "president of india", "governor")):
        return "government_shareholding_candidate"
    if "investor education" in value or "protection fund" in value:
        return "investor_education_protection_fund_candidate"
    if "custodian" in value or "dr holder" in value:
        return "custodian_or_depository_receipt_holder_candidate"
    if "shareholding pattern" in value:
        return "shareholding_pattern_aggregate_candidate"
    if "indian member" in value:
        return "indian_shareholding_aggregate_candidate"
    if any(term in value for term in ("public", "individual", "retail")):
        return "public_candidate"
    return "unclassified"


def extract_shareholding_xbrl(payload: bytes, expected_entity_ids: set[str]) -> dict:
    """Extract facts only when exactly one verified issuer is present.

    This keeps raw units, contexts and dimensions. It deliberately does not
    infer percentages from share counts or assume an XBRL concept's meaning.
    """
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False, huge_tree=False)
    root = etree.fromstring(payload, parser=parser)
    contexts, units, entities = {}, {}, set()
    for node in root.iter():
        name = local_name(node.tag)
        if name == "context":
            cid = node.get("id", "").strip()
            identifier = next((x.text or "" for x in node.iter() if local_name(x.tag) == "identifier"), "").strip()
            if identifier:
                entities.add(identifier)
            period = {}
            dimensions = []
            for item in node.iter():
                tag = local_name(item.tag)
                if tag in {"startdate", "enddate", "instant"}:
                    period[tag] = (item.text or "").strip()
                elif tag in {"explicitmember", "typedmember"}:
                    dimensions.append({
                        "dimension": item.get("dimension", ""),
                        "member": " ".join(item.itertext()).strip(),
                    })
            if cid:
                contexts[cid] = {"entity": identifier, "period": period, "dimensions": dimensions}
        elif name == "unit":
            uid = node.get("id", "").strip()
            measures = [("".join(x.itertext())).strip() for x in node.iter() if local_name(x.tag) == "measure"]
            if uid:
                units[uid] = [x for x in measures if x]
    expected = {str(x).strip() for x in expected_entity_ids if str(x).strip()}
    identity_ok = len(entities) == 1 and entities.issubset(expected)
    facts = []
    for node in root.iter():
        cref = node.get("contextRef", "").strip()
        ctx = contexts.get(cref)
        if not cref or not ctx or len(node):
            continue
        raw = ("".join(node.itertext())).strip().replace(",", "")
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", raw):
            continue
        concept = local_name(node.tag)
        dimensions = ctx["dimensions"]
        facts.append({
            "concept": concept, "raw_value": raw, "context_ref": cref,
            "entity": ctx["entity"], "period": ctx["period"],
            "dimensions": dimensions,
            "unit_ref": node.get("unitRef", ""),
            "unit": units.get(node.get("unitRef", ""), []),
            "decimals": node.get("decimals", ""),
            "shareholder_group_candidate": shareholder_group(concept, dimensions),
            "is_percentage_concept_candidate": (
                ("percent" in concept or "percentage" in concept)
                and any(term in concept for term in ("shareholding", "shares", "votingrights"))
            ),
        })
    return {
        "identity_valid": identity_ok,
        "entity_ids": sorted(entities),
        "expected_entity_ids": sorted(expected),
        "contexts": contexts,
        "units": units,
        "facts": facts,
        "eligible_for_ownership_scoring": False,
        "scoring_blockers": [
            "percentage_scale_and_unit_semantics_not_independently_verified",
            "shareholder_group_taxonomy_mapping_requires_review",
            "reported_shareholding_totals_not_yet_reconciled",
            "dated_cross_exchange_entity_crosswalk_required_for_each_issuer",
        ],
        "note": "Raw XBRL facts only. Enable scoring only after taxonomy, unit, period and filing reconciliation.",
    }
