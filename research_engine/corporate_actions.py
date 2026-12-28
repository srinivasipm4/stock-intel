"""Effective-dated corporate-action price adjustments for splits and bonus issues."""
from __future__ import annotations

from datetime import date, datetime


SUPPORTED = {"split", "subdivision", "stock_split", "bonus", "consolidation"}


def _day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _factor(action: dict) -> float | None:
    kind = str(action.get("action_type") or "").strip().lower().replace(" ", "_")
    if kind not in SUPPORTED:
        return None
    if not action.get("source_url"):
        raise ValueError("Corporate actions require a source URL")
    if not action.get("ex_date"):
        raise ValueError("Corporate actions require an ex-date")
    if kind == "bonus":
        existing = float(action.get("existing_shares") or 0)
        bonus = float(action.get("bonus_shares") or 0)
        if existing <= 0 or bonus <= 0:
            raise ValueError("Bonus action requires positive existing_shares and bonus_shares")
        return existing / (existing + bonus)
    old_shares = float(action.get("old_shares") or 0)
    new_shares = float(action.get("new_shares") or 0)
    if old_shares <= 0 or new_shares <= 0:
        raise ValueError("Split/consolidation requires positive old_shares and new_shares")
    return old_shares / new_shares


def adjust_price_history_for_corporate_actions(records: list[dict],
                                               actions: list[dict]) -> dict:
    """Adjust only historical prices before each ex-date.

    Splits, subdivisions, consolidations and bonus issues are supported.
    Cash dividends, rights issues and demergers are intentionally not adjusted
    because their fair-value adjustment needs additional verified inputs.
    """
    normalized = []
    applied_actions = []
    excluded_actions = []
    for action in actions or []:
        kind = str(action.get("action_type") or "").strip().lower().replace(" ", "_")
        if kind not in SUPPORTED:
            excluded_actions.append({
                "action_type": kind, "ex_date": action.get("ex_date"),
                "reason": "unsupported_or_requires_additional_inputs",
                "source_url": action.get("source_url"),
            })
            continue
        factor = _factor(action)
        normalized.append((_day(action["ex_date"]), factor, action))
        applied_actions.append({
            "action_type": kind, "ex_date": _day(action["ex_date"]).isoformat(),
            "factor": factor, "source_url": action["source_url"],
        })

    output = []
    for original in records or []:
        row = dict(original)
        trade_day = _day(row["trade_date"])
        total_factor = 1.0
        action_ids = []
        for ex_date, factor, action in normalized:
            if trade_day < ex_date:
                total_factor *= factor
                action_ids.append(action.get("action_id") or action.get("action_type"))
        row["adjustment_factor"] = total_factor
        row["actions_applied"] = action_ids
        for field in ("open", "high", "low", "close"):
            value = row.get(field)
            if value is not None:
                row["adjusted_" + field] = float(value) * total_factor
        if row.get("close") is not None:
            row["adjusted_close"] = float(row["close"]) * total_factor
        output.append(row)

    return {
        "rows": output,
        "applied_actions": applied_actions,
        "excluded_actions": excluded_actions,
        "return_basis": "price_return_split_bonus_adjusted_excludes_cash_dividends",
    }
