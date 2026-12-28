"""Transparent, zero-AI financial metrics and multi-factor opportunity scoring."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping
import math


OPPORTUNITY_WEIGHTS = {
    "business_quality": 25.0,
    "growth_reinvestment": 25.0,
    "valuation": 20.0,
    "ownership_governance": 15.0,
    "industry_opportunity": 10.0,
    "price_momentum": 5.0,
}
MIN_COMPONENTS = 4
MIN_WEIGHT_COVERAGE = 0.60


def safe_ratio(numerator, denominator):
    try:
        n, d = float(numerator), float(denominator)
    except (TypeError, ValueError):
        return None
    if d <= 0:
        return None
    value = n / d
    return value if value == value and abs(value) != float("inf") else None


def _growth(current_value, previous_value):
    try:
        current_number, previous_number = float(current_value), float(previous_value)
    except (TypeError, ValueError):
        return None
    if previous_number <= 0:
        return None
    return safe_ratio(current_number - previous_number, previous_number)


def _percentage_ratio(numerator, denominator):
    value = safe_ratio(numerator, denominator)
    if value is None:
        return None
    percentage = value * 100.0
    return percentage if 0 <= percentage <= 100 else None


def calculate_financial_metrics(current: Mapping, previous: Mapping | None = None) -> dict:
    """Calculate only ratios whose inputs and reporting periods are supplied."""
    previous = previous or {}
    revenue_growth = None
    pat_growth = None
    if previous:
        revenue_growth = _growth(current.get("revenue"), previous.get("revenue"))
        pat_growth = _growth(current.get("pat"), previous.get("pat"))
    return {
        "revenue_growth": revenue_growth,
        "pat_growth": pat_growth,
        "roe": safe_ratio(current.get("pat"), current.get("average_equity")),
        "roce": safe_ratio(current.get("ebit"), current.get("capital_employed")),
        "operating_cash_to_pat": safe_ratio(current.get("operating_cash_flow"), current.get("pat")),
        "debt_to_equity": safe_ratio(current.get("total_debt"), current.get("total_equity")),
        "promoter_pledge_pct": _percentage_ratio(current.get("pledged_promoter_shares"), current.get("promoter_shares")),
    }


SECTOR_METRIC_REQUIREMENTS = {
    "banks": ("ROA", "NIM", "cost_to_income", "GNPA", "NNPA", "slippages", "credit_cost", "CET1", "CRAR", "deposit_growth", "advances_growth"),
    "nbfcs": ("ROA", "ROE", "NIM_or_NTM", "GNPA_or_stage3", "credit_cost", "provision_coverage", "CRAR", "debt_equity", "gearing"),
    "non_financial": ("revenue_growth", "EBITDA_margin", "ROCE", "operating_cash_flow", "cash_conversion", "debt_equity", "working_capital_days"),
}


def score_opportunity(component_scores: Mapping[str, float | None],
                      weights: Mapping[str, float] | None = None) -> dict:
    """Reweight available validated component scores only when coverage is adequate."""
    weights = dict(weights or OPPORTUNITY_WEIGHTS)
    if not weights or any(not math.isfinite(float(v)) or float(v) <= 0 for v in weights.values()):
        raise ValueError("All opportunity weights must be finite and positive")
    if set(component_scores) - set(weights):
        raise ValueError("Unknown opportunity-score component supplied")
    available = {}
    for name, value in component_scores.items():
        if value is None:
            continue
        score = float(value)
        if not 0 <= score <= 100:
            raise ValueError(f"{name} score must be between 0 and 100")
        if weights.get(name, 0) <= 0:
            raise ValueError(f"{name} weight must be positive")
        available[name] = score
    covered_weight = sum(weights[name] for name in available) / sum(weights.values())
    if len(available) < MIN_COMPONENTS or covered_weight < MIN_WEIGHT_COVERAGE:
        return {
            "status": "INSUFFICIENT_DATA", "score": None,
            "available_components": len(available),
            "weight_coverage": covered_weight,
            "available_weight": sum(weights[n] for n in available),
        }
    available_weight = sum(weights[name] for name in available)
    score = sum(available[name] * weights[name] for name in available) / available_weight
    return {
        "status": "CALCULATED", "score": round(score, 2),
        "available_components": len(available),
        "weight_coverage": covered_weight,
        "available_weight": available_weight,
    }


def validate_peer_comparability(company_type: str, metric_names: list[str]) -> dict:
    key = company_type.strip().lower().replace(" ", "_")
    if key not in SECTOR_METRIC_REQUIREMENTS:
        raise ValueError("company_type must be banks, nbfcs or non_financial")
    required = set(SECTOR_METRIC_REQUIREMENTS[key])
    present = set(metric_names or [])
    return {"company_type": key, "required_metrics": sorted(required),
            "missing_metrics": sorted(required - present),
            "comparable": required.issubset(present)}



def peer_percentile_score(value, peer_values, *, higher_is_better: bool = True) -> float | None:
    """Map a metric to an empirical 0-100 peer percentile.

    Requires a like-for-like peer set supplied by the caller. Ties use the
    midpoint rank. The function never invents an industry benchmark.
    """
    try:
        target = float(value)
        peers = sorted(float(x) for x in peer_values
                       if x is not None and float(x) == float(x)
                       and abs(float(x)) != float("inf"))
    except (TypeError, ValueError):
        return None
    if not peers or target != target or abs(target) == float("inf"):
        return None
    less = sum(x < target for x in peers)
    equal = sum(x == target for x in peers)
    percentile = 100.0 * (less + 0.5 * equal) / len(peers)
    return round(percentile if higher_is_better else 100.0 - percentile, 2)
