"""Deterministic technical metrics from validated date-sorted exchange EOD rows."""
from __future__ import annotations

from datetime import date, datetime


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def calculate_price_metrics(records: list[dict]) -> dict:
    """Use trading sessions and never mix raw and adjusted price bases."""
    normalized = []
    for item in records or []:
        day = _as_date(item["trade_date"])
        price = item.get("adjusted_close")
        basis = "adjusted_close"
        if price is None:
            price, basis = item.get("close"), "raw_close"
        try:
            price = float(price)
        except (TypeError, ValueError):
            continue
        if price > 0:
            normalized.append((day, price, item, basis))
    normalized.sort(key=lambda x: x[0])
    by_day = {}
    for entry in normalized:
        by_day.setdefault(entry[0], []).append(entry)
    duplicates = {day.isoformat(): len(items) for day, items in by_day.items() if len(items) > 1}
    if duplicates:
        return {"status": "AMBIGUOUS_DUPLICATE_SESSIONS", "duplicate_dates": duplicates}
    normalized = [items[0] for items in by_day.values()]
    if not normalized:
        return {"status": "INSUFFICIENT_DATA", "sessions": 0}

    closes = [x[1] for x in normalized]
    bases = [x[3] for x in normalized]
    latest = normalized[-1]
    result = {
        "status": "OK",
        "as_of": latest[0].isoformat(),
        "close": latest[1],
        "sessions": len(normalized),
        "price_basis": latest[3],
        "adjustment_warning": (
            "Raw exchange closes are not adjusted for corporate actions."
            if latest[3] != "adjusted_close" else None
        ),
        "daily_return": (
            closes[-1] / closes[-2] - 1
            if len(closes) >= 2 and bases[-1] == bases[-2] else None
        ),
        "weekly_return": (
            closes[-1] / closes[-6] - 1
            if len(closes) >= 6 and len(set(bases[-6:])) == 1 else None
        ),
        "sma20": (
            sum(closes[-20:]) / 20
            if len(closes) >= 20 and len(set(bases[-20:])) == 1 else None
        ),
        "sma50": (
            sum(closes[-50:]) / 50
            if len(closes) >= 50 and len(set(bases[-50:])) == 1 else None
        ),
        "mixed_price_basis": len(set(bases)) > 1,
    }

    volumes = []
    for _, _, item, _ in normalized:
        try:
            volume = float(item.get("volume"))
            volumes.append(volume if volume >= 0 else None)
        except (TypeError, ValueError):
            volumes.append(None)
    previous_20 = volumes[-21:-1]
    if len(previous_20) == 20 and all(v is not None for v in previous_20) and volumes[-1] is not None:
        average = sum(previous_20) / 20
        result["volume_vs_previous_20_sessions"] = volumes[-1] / average if average > 0 else None
    else:
        result["volume_vs_previous_20_sessions"] = None

    delivery = []
    for _, _, item, _ in normalized[-5:]:
        try:
            value = float(item.get("delivery_pct"))
            delivery.append(value if 0 <= value <= 100 else None)
        except (TypeError, ValueError):
            delivery.append(None)
    available_delivery = [v for v in delivery if v is not None]
    result["delivery_pct_latest"] = delivery[-1] if delivery else None
    result["delivery_pct_5_session_average"] = (
        sum(available_delivery) / len(available_delivery) if available_delivery else None
    )

    if len(normalized) >= 252 and all(
        x[3] == "adjusted_close" for x in normalized[-252:]
    ):
        period = closes[-252:]
        high, low = max(period), min(period)
        result.update({
            "adjusted_52w_high_close": high,
            "adjusted_52w_low_close": low,
            "distance_from_52w_high": latest[1] / high - 1,
            "distance_from_52w_low": latest[1] / low - 1,
            "52w_status": "ADJUSTED_HISTORY_AVAILABLE",
        })
    else:
        result.update({
            "adjusted_52w_high_close": None,
            "adjusted_52w_low_close": None,
            "distance_from_52w_high": None,
            "distance_from_52w_low": None,
            "52w_status": "REQUIRES_252_SPLIT_BONUS_ADJUSTED_SESSIONS",
        })
    return result
