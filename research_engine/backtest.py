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


def _aware_timestamp(value, field_name: str) -> datetime:
    if not value:
        raise ValueError(f"missing_{field_name}")
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"naive_{field_name}")
    return dt


def evaluate_point_in_time_signals(signals: list[dict], price_history: dict[str, list[dict]],
                                   holding_sessions: int = 252,
                                   historical_universe_includes_delisted: bool = False) -> dict:
    """Evaluate forward price returns without same-day-close lookahead.

    Signal and data-availability timestamps must be timezone-aware. Entry is
    the first caller-supplied adjusted close strictly after the signal date.
    This function cannot infer which corporate-action adjustments the caller
    applied; it never adds or reinvests cash dividends.
    """
    if not historical_universe_includes_delisted:
        return {
            "status": "BLOCKED_SURVIVORSHIP_BIAS",
            "reason": "Point-in-time universe must include delisted and suspended securities",
        }
    if holding_sessions < 1:
        raise ValueError("holding_sessions must be positive")

    results, rejected, censored = [], [], []
    for signal in signals or []:
        code = str(signal.get("stock_code") or "")
        try:
            signal_ts = _aware_timestamp(signal.get("signal_timestamp_utc"), "signal_timestamp_utc")
            available_ts = _aware_timestamp(signal.get("data_available_at_utc"), "data_available_at_utc")
        except (ValueError, TypeError, OverflowError) as exc:
            rejected.append({"stock_code": code, "reason": str(exc)})
            continue
        if available_ts > signal_ts:
            rejected.append({"stock_code": code, "reason": "lookahead_data"})
            continue

        signal_day = signal_ts.date()
        history = []
        invalid_row = False
        for row in price_history.get(code, []):
            if row.get("adjusted_close") is None:
                continue
            try:
                trade_day = _day(row["trade_date"])
                adjusted_close = float(row["adjusted_close"])
            except (KeyError, TypeError, ValueError):
                rejected.append({"stock_code": code, "reason": "invalid_price_history_row"})
                invalid_row = True
                break
            if adjusted_close <= 0:
                rejected.append({"stock_code": code, "reason": "invalid_adjusted_price"})
                invalid_row = True
                break
            history.append((trade_day, adjusted_close, row))
        if invalid_row:
            continue
        if not history:
            rejected.append({"stock_code": code, "reason": "no_adjusted_price_history"})
            continue

        history.sort(key=lambda item: item[0])
        history_days = [item[0] for item in history]
        if len(history_days) != len(set(history_days)):
            rejected.append({"stock_code": code, "reason": "duplicate_price_sessions"})
            continue

        # Never enter at the signal-day close: that close may not have been
        # available when the signal was generated.
        forward_rows = [item for item in history if item[0] > signal_day]
        if not forward_rows:
            censored.append({"stock_code": code, "reason": "no_post_signal_entry_session"})
            continue
        if len(forward_rows) < holding_sessions:
            censored.append({"stock_code": code, "reason": "insufficient_forward_history"})
            continue

        entry = forward_rows[0]
        exit_row = forward_rows[holding_sessions - 1]
        entry_price, exit_price = entry[1], exit_row[1]
        ratio = exit_price / entry_price
        results.append({
            "stock_code": code,
            "signal_timestamp_utc": signal_ts.isoformat(),
            "data_available_at_utc": available_ts.isoformat(),
            "entry_date": entry[0].isoformat(),
            "exit_date": exit_row[0].isoformat(),
            "score": signal.get("score"),
            "forward_return": ratio - 1,
            "multibagger_2x": ratio >= 2.0,
            "return_type": "caller_supplied_adjusted_close_price_return_not_total_return",
        })

    returns = [item["forward_return"] for item in results]
    return {
        "status": "CALCULATED" if results else "INSUFFICIENT_COMPLETED_OUTCOMES",
        "holding_sessions": holding_sessions,
        "signals_received": len(signals or []),
        "evaluated": len(results),
        "censored": censored,
        "rejected": rejected,
        "hit_rate_2x": sum(item["multibagger_2x"] for item in results) / len(results) if results else None,
        "median_forward_return": median(returns) if returns else None,
        "outcomes": results,
        "transaction_costs_included": False,
        "benchmark_adjustment_included": False,
        "adjustment_basis": "unknown_from_price_history_input",
        "cash_dividend_adjustment_included": None,
    }
