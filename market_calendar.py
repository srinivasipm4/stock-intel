"""Fail-closed NSE/BSE equity trading calendar.

Keep this calendar aligned with the exchanges' annual capital-market/equity
holiday notices. Unknown years are treated as closed until a verified calendar
is added, so a stale calendar cannot cause holiday-time alerts.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Regular weekday closures common to the NSE capital-market and BSE equity
# segments. Weekend holidays and special Muhurat sessions are not regular
# Watchlist monitoring sessions.
MARKET_HOLIDAYS = {
    2026: frozenset({
        date(2026, 1, 26), date(2026, 3, 3), date(2026, 3, 26),
        date(2026, 3, 31), date(2026, 4, 3), date(2026, 4, 14),
        date(2026, 5, 1), date(2026, 5, 28), date(2026, 6, 26),
        date(2026, 9, 14), date(2026, 10, 2), date(2026, 10, 20),
        date(2026, 11, 10), date(2026, 11, 24), date(2026, 12, 25),
    }),
    2027: frozenset({
        date(2027, 1, 26), date(2027, 3, 10), date(2027, 3, 22),
        date(2027, 3, 26), date(2027, 4, 14), date(2027, 4, 15),
        date(2027, 4, 19), date(2027, 5, 17), date(2027, 6, 16),
        date(2027, 10, 29),
    }),
}


def market_date(value: date | datetime | None = None) -> date:
    """Normalize a date or datetime to the India market calendar date."""
    if value is None:
        return datetime.now(IST).date()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=IST)
        else:
            value = value.astimezone(IST)
        return value.date()
    if isinstance(value, date):
        return value
    raise TypeError("market date must be a date or datetime")


def is_supported_market_calendar_year(year: int) -> bool:
    return int(year) in MARKET_HOLIDAYS


def is_market_trading_day(value: date | datetime | None = None) -> bool:
    """Return whether NSE/BSE regular equity markets are open on this date.

    Unknown years fail closed. Weekend Muhurat sessions need an explicit
    exchange schedule and are intentionally outside the regular monitor.
    """
    day = market_date(value)
    if day.weekday() >= 5 or day.year not in MARKET_HOLIDAYS:
        return False
    return day not in MARKET_HOLIDAYS[day.year]

