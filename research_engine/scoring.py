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
        "promoter_pledge_pct": _percentage_ratio(
            current.get("pledged_promoter_shares"), current.get("promoter_shares")
        ),
    }


def validate_balance_sheet_equation(total_assets: float, total_equity: float,
                                  total_liabilities: float, tolerance: float = 0.01) -> dict:
    """Check assets = equity + liabilities after unit normalization."""
    values = (float(total_assets), float(total_equity), float(total_liabilities), float(tolerance))
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Balance-sheet values and tolerance must be finite")
    if any(value < 0 for value in values) or tolerance < 0:
        raise ValueError("Balance-sheet values and tolerance must be non-negative")
    difference = values[0] - (values[1] + values[2])
    return {
        "valid": abs(difference) <= tolerance,
        "difference": difference,
        "tolerance": tolerance,
        "equation": "total_assets_equals_total_equity_plus_total_liabilities",
    }


def calculate_financial_metrics_from_facts(
    revenue: float,
    pat: float,
    average_equity: float,
    ebit: float,
    capital_employed: float,
    operating_cash_flow: float,
    total_debt: float,
    total_equity: float,
    promoter_pledge_pct: float | None = None,
    *,
    pat_attributable_to_owners: float | None = None,
    previous_revenue: float | None = None,
    previous_pat: float | None = None,
    ebitda: float | None = None,
    average_total_assets: float | None = None,
    current_assets: float | None = None,
    current_liabilities: float | None = None,
    finance_costs: float | None = None,
    capital_expenditure: float | None = None,
    statement_basis: str,
    currency_unit: str,
    period_type: str,
    growth_basis: str | None = None,
) -> dict:
    """Calculate deterministic ratios from explicitly normalized financial facts.

    Monetary inputs must use one consistent unit (INR_CRORE).
    average_equity should be average equity attributable to owners when
    pat_attributable_to_owners is supplied; otherwise ROE is group PAT over
    average total equity. capital_employed is average capital employed.
    capital_expenditure is supplied as a positive magnitude.
    """
    statement_basis = str(statement_basis).strip().upper()
    currency_unit = str(currency_unit).strip().upper()
    period_type = str(period_type).strip().upper()
    if statement_basis not in {"CONSOLIDATED", "STANDALONE"}:
        raise ValueError("statement_basis must be CONSOLIDATED or STANDALONE")
    if currency_unit != "INR_CRORE":
        raise ValueError("financial facts must be normalized to INR_CRORE")
    if period_type not in {"ANNUAL", "QUARTERLY"}:
        raise ValueError("period_type must be ANNUAL or QUARTERLY")
    if previous_revenue is not None or previous_pat is not None:
        growth_basis = str(growth_basis or "").strip().upper()
        if growth_basis not in ({"YOY"} if period_type == "ANNUAL" else {"YOY", "QOQ"}):
            raise ValueError("growth_basis must match the reporting period comparison")
    if promoter_pledge_pct is not None:
        promoter_pledge_pct = _percentage_ratio(promoter_pledge_pct, 100)
    roe_numerator = pat_attributable_to_owners if pat_attributable_to_owners is not None else pat
    revenue_growth = _growth(revenue, previous_revenue) if previous_revenue is not None else None
    pat_growth = _growth(pat, previous_pat) if previous_pat is not None else None
    return {
        "statement_basis": statement_basis,
        "currency_unit": currency_unit,
        "period_type": period_type,
        "growth_basis": growth_basis,
        "revenue_growth": revenue_growth,
        "pat_growth": pat_growth,
        "profit_growth": pat_growth,
        "roe": safe_ratio(roe_numerator, average_equity),
        "roe_basis": (
            "owners_pat_over_average_owner_equity"
            if pat_attributable_to_owners is not None
            else "group_pat_over_average_total_equity"
        ),
        "roce": safe_ratio(ebit, capital_employed),
        "roce_basis": "ebit_over_average_capital_employed",
        "operating_cash_to_pat": safe_ratio(operating_cash_flow, pat),
        "operating_cash_to_pat_basis": "group_operating_cash_flow_over_group_pat",
        "debt_to_equity": safe_ratio(total_debt, total_equity),
        "debt_to_equity_basis": "gross_borrowings_over_total_equity",
        "promoter_pledge_pct": promoter_pledge_pct,
        "ebitda_margin": safe_ratio(ebitda, revenue) if ebitda is not None else None,
        "roa": safe_ratio(pat, average_total_assets) if average_total_assets is not None else None,
        "current_ratio": safe_ratio(current_assets, current_liabilities)
            if current_assets is not None and current_liabilities is not None else None,
        "interest_coverage": safe_ratio(ebit, finance_costs) if finance_costs is not None else None,
        "free_cash_flow": (
            operating_cash_flow - capital_expenditure
            if capital_expenditure is not None else None
        ),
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
