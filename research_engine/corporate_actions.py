"""Effective-dated price adjustments for splits, bonus, dividends and rights.

All actions must be backed by an official source, with an exchange ex-date and
explicit numeric terms. Unsupported actions are reported and never guessed.
"""
from __future__ import annotations

from datetime import date, datetime
import math
from math import isfinite
from urllib.parse import urlsplit


SUPPORTED = {"split", "subdivision", "stock_split", "bonus", "consolidation",
             "cash_dividend", "dividend", "rights_issue"}


def _day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _factor(action: dict) -> float:
    kind = str(action.get("action_type") or "").strip().lower().replace(" ", "_")
    if kind not in SUPPORTED:
        raise ValueError(f"Unsupported corporate action: {kind}")
    source_url = str(action.get("source_url") or "").strip()
    parts = urlsplit(source_url)
    host = (parts.hostname or "").lower()
    official_host = (
        host in {"nseindia.com", "nseindia.in", "bseindia.com", "bseindia.in"}
        or host.endswith(".nseindia.com") or host.endswith(".nseindia.in")
        or host.endswith(".bseindia.com") or host.endswith(".bseindia.in")
    )
    if (parts.scheme != "https" or not official_host or parts.username
            or parts.password or parts.port not in (None, 443)):
        raise ValueError("Corporate actions require a verified official NSE/BSE HTTPS source URL")
    if not action.get("ex_date"):
        raise ValueError("Corporate actions require an ex-date")

    if kind == "bonus":
        existing = float(action.get("existing_shares") or 0)
        bonus = float(action.get("bonus_shares") or 0)
        if existing <= 0 or bonus <= 0:
            raise ValueError("Bonus requires positive existing_shares and bonus_shares")
        return existing / (existing + bonus)

    if kind in {"split", "subdivision", "stock_split", "consolidation"}:
        old_shares = float(action.get("old_shares") or 0)
        new_shares = float(action.get("new_shares") or 0)
        if old_shares <= 0 or new_shares <= 0:
            raise ValueError("Split/consolidation requires positive old_shares and new_shares")
        return old_shares / new_shares

    if kind in {"cash_dividend", "dividend"}:
        previous_close = float(action.get("previous_close") or 0)
        dividend = float(action.get("dividend_per_share") or 0)
        if previous_close <= 0 or dividend <= 0 or dividend >= previous_close:
            raise ValueError("Cash dividend requires 0 < dividend_per_share < previous_close")
        # Back-adjust the pre-ex-date price by the theoretical ex-dividend factor.
        return (previous_close - dividend) / previous_close

    if kind == "rights_issue":
        old_shares = float(action.get("existing_shares") or 0)
        new_shares = float(action.get("rights_shares") or 0)
        previous_close = float(action.get("previous_close") or 0)
        subscription = float(action.get("subscription_price") or 0)
        if old_shares <= 0 or new_shares <= 0 or previous_close <= 0 or subscription < 0:
            raise ValueError("Rights issue requires share ratio, previous_close and subscription_price")
        terp = (old_shares * previous_close + new_shares * subscription) / (old_shares + new_shares)
        return terp / previous_close

    raise ValueError(f"Unsupported corporate action: {kind}")


def adjust_price_history_for_corporate_actions(records: list[dict],
                                               actions: list[dict]) -> dict:
    """Adjust only observations before each verified ex-date.

    Outputs are split/bonus/dividend/rights price-adjusted, not a dividend-
    reinvested total-return index. Each action retains its source and factor.
    Demergers, mergers, buybacks and complex capital reorganisations are
    excluded pending an explicitly validated fair-value methodology.
    """
    normalized, applied_actions, excluded_actions = [], [], []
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
        ex_date = _day(action["ex_date"])
        if not isfinite(factor) or factor <= 0:
            raise ValueError(f"Adjustment factor must be finite and positive: {kind} / {factor}")
        normalized.append((ex_date, factor, action))
        applied_actions.append({
            "action_type": kind, "ex_date": ex_date.isoformat(),
            "factor": factor, "source_url": action["source_url"],
            "action_id": action.get("action_id"),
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
        "return_basis": "split_bonus_cash_dividend_rights_price_adjusted_not_dividend_reinvested_total_return",
    }
