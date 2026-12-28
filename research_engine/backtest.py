"""Point-in-time evaluation helpers for long-horizon opportunity screens."""
from __future__ import annotations

from datetime import date, datetime
from statistics import median


def _day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def evaluate_point_in_time_signals(signals: list[dict], price_history: dict[str, list[dict]],
                                   holding_sessions: int = 252,
                                   historical_universe_includes_delisted: bool = False) -> dict:
    """Evaluate forward returns only if data was available at signal time.

    Requires a point-in-time universe including delisted stocks and adjusted
    prices. Incomplete outcomes are censored rather than counted as failures.
    """
    if not historical_universe_includes_delisted:
        return {"status": "BLOCKED_SURVIVORSHIP_BIAS",
                "reason": "Point-in-time universe must include delisted and suspended securities"}
    if holding_sessions < 1:
        raise ValueError("holding_sessions must be positive")
    results, rejected, censored = [], [], []
    for signal in signals or []:
        code = str(signal.get("stock_code") or "")
        signal_day = _day(signal["signal_date"])
        available_at = signal.get("data_available_at")
        if not available_at:
            rejected.append({"stock_code": code, "reason": "missing_data_availability_timestamp"})
            continue
        if _day(available_at) > signal_day:
            rejected.append({"stock_code": code, "reason": "lookahead_data"})
            continue
        history = sorted(
            [x for x in price_history.get(code, []) if x.get("adjusted_close") is not None],
            key=lambda x: _day(x["trade_date"]),
        )
        history_days = [_day(x["trade_date"]) for x in history]
        if len(history_days) != len(set(history_days)):
            rejected.append({"stock_code": code, "reason": "duplicate_price_sessions"})
            continue
        prior = [x for x in history if _day(x["trade_date"]) <= signal_day]
        if not prior:
            rejected.append({"stock_code": code, "reason": "no_entry_price_on_or_before_signal"})
            continue
        entry = prior[-1]
        future = [x for x in history if _day(x["trade_date"]) > _day(entry["trade_date"])]
        if len(future) < holding_sessions:
            censored.append({"stock_code": code, "reason": "insufficient_forward_history"})
            continue
        exit_row = future[holding_sessions - 1]
        entry_price, exit_price = float(entry["adjusted_close"]), float(exit_row["adjusted_close"])
        if entry_price <= 0 or exit_price <= 0:
            rejected.append({"stock_code": code, "reason": "invalid_adjusted_price"})
            continue
        results.append({
            "stock_code": code, "signal_date": signal_day.isoformat(),
            "entry_date": _day(entry["trade_date"]).isoformat(),
            "exit_date": _day(exit_row["trade_date"]).isoformat(),
            "score": signal.get("score"),
            "forward_return": exit_price / entry_price - 1,
            "multibagger_2x": exit_price / entry_price >= 2.0,
        })
    returns = [x["forward_return"] for x in results]
    return {
        "status": "CALCULATED" if results else "INSUFFICIENT_COMPLETED_OUTCOMES",
        "holding_sessions": holding_sessions, "signals_received": len(signals or []),
        "evaluated": len(results), "censored": censored, "rejected": rejected,
        "hit_rate_2x": sum(x["multibagger_2x"] for x in results) / len(results) if results else None,
        "median_forward_return": median(returns) if returns else None,
        "outcomes": results, "transaction_costs_included": False,
        "benchmark_adjustment_included": False,
    }
