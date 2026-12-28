"""Exchange/security identity normalisation with effective-date support."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
from typing import Iterable


@dataclass(frozen=True)
class SecurityKey:
    exchange: str
    segment: str
    symbol_or_code: str

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.segment}:{self.symbol_or_code}"


# SME classification comes from verified exchange segment information, not
# ticker spelling. This small override set only covers the four user-reported
# GOOGLEFINANCE gaps; expand from dated exchange security masters.
KNOWN_SEGMENTS = {
    ("NSE", "GGBL"): "SME",
    ("NSE", "TAC"): "SME",
    ("NSE", "ORIANA"): "SME",
}


def parse_watchlist_code(code: str) -> SecurityKey:
    raw = str(code or "").strip().upper()
    if not raw:
        raise ValueError("Empty security code")
    parts = [p for p in raw.split(":") if p]
    if len(parts) < 2:
        raise ValueError(f"Unrecognised exchange code: {raw}")
    exchange = parts[0]
    if exchange in {"BOM", "BSE"}:
        if len(parts) != 2 or not parts[1].isdigit():
            raise ValueError(f"BSE code must end in a numeric scrip code: {raw}")
        return SecurityKey("BSE", "EQUITY", parts[1])
    if exchange != "NSE":
        raise ValueError(f"Unsupported exchange prefix: {exchange}")
    if len(parts) == 2 and parts[1] == "SME":
        raise ValueError("NSE SME code must include a symbol")
    if len(parts) == 3 and parts[1] == "SME":
        segment, symbol = "SME", parts[2]
    elif len(parts) == 2:
        symbol = parts[1]
        segment = KNOWN_SEGMENTS.get((exchange, symbol), "EQUITY")
    else:
        raise ValueError(f"Unrecognised NSE code: {raw}")
    if not re.fullmatch(r"[A-Z0-9&._-]+", symbol):
        raise ValueError(f"Invalid NSE symbol: {symbol}")
    return SecurityKey("NSE", segment, symbol)


def validate_security_rows(rows: Iterable[dict]) -> dict:
    """Audit watchlist identifiers; never silently discard ambiguous rows."""
    seen = set()
    duplicates, invalid, blank = [], [], []
    valid = []
    for row_no, row in enumerate(rows or [], start=2):
        code = str(row.get("CODE", "")).strip().upper()
        if not code:
            blank.append(row_no)
            continue
        if code in seen:
            duplicates.append({"row": row_no, "code": code})
            continue
        seen.add(code)
        try:
            key = parse_watchlist_code(code)
        except ValueError as exc:
            invalid.append({"row": row_no, "code": code, "reason": str(exc)})
            continue
        valid.append({"row": row_no, "code": code, "key": key})
    return {
        "valid": valid, "duplicates": duplicates, "invalid": invalid,
        "blank_rows": blank, "unique_codes": len(seen),
    }


def security_match(record: dict, key: SecurityKey) -> bool:
    """Match an EOD row using exchange-specific identity fields."""
    exchange = str(record.get("exchange", "")).upper()
    if exchange and exchange != key.exchange:
        return False
    if key.exchange == "BSE":
        code = str(record.get("scrip_code") or record.get("symbol") or "").strip()
        return code.lstrip("0") == key.symbol_or_code.lstrip("0")
    symbol = str(record.get("symbol") or "").strip().upper()
    segment = str(record.get("segment") or "EQUITY").strip().upper()
    return symbol == key.symbol_or_code and segment in {key.segment, "SM" if key.segment == "SME" else key.segment}



@dataclass(frozen=True)
class EffectiveSecurityIdentity:
    exchange: str
    segment: str
    symbol_or_code: str
    isin: str | None
    effective_from: date
    effective_to: date | None = None
    date_basis: str = "official"

    def active_on(self, on_date: date) -> bool:
        return self.effective_from <= on_date and (
            self.effective_to is None or on_date <= self.effective_to
        )



def build_effective_security_history(snapshot_rows: Iterable[dict]) -> dict:
    """Infer identity intervals from dated daily snapshots without calling them official dates.

    A transition is dated to the first snapshot where the new identity appears.
    The previous interval closes the day before that observation. The returned
    date_basis explicitly marks these boundaries as snapshot-inferred.
    Conflicting identities observed for the same symbol/date are quarantined.
    """
    grouped = {}
    for row in snapshot_rows or []:
        observed = row.get("observed_on")
        if isinstance(observed, datetime):
            observed = observed.date()
        elif isinstance(observed, str):
            try:
                observed = date.fromisoformat(observed[:10])
            except ValueError:
                continue
        if not isinstance(observed, date):
            continue
        exchange = str(row.get("exchange") or "").upper()
        segment = str(row.get("segment") or "").upper()
        symbol = str(row.get("symbol_or_code") or row.get("symbol") or row.get("scrip_code") or "").upper()
        isin = str(row.get("isin") or "").upper() or None
        series = str(row.get("series") or "").upper()
        code = str(row.get("scrip_code") or "")
        if not exchange or not segment or not symbol or not isin:
            continue
        key = (exchange, segment, symbol)
        grouped.setdefault(key, {}).setdefault(observed, set()).add((isin, series, code))

    records, ambiguous = [], []
    for (exchange, segment, symbol), daily in sorted(grouped.items()):
        valid_observations = []
        has_ambiguous_day = False
        for observed, identities in sorted(daily.items()):
            if len(identities) != 1:
                has_ambiguous_day = True
                ambiguous.append({
                    "exchange": exchange, "segment": segment,
                    "symbol_or_code": symbol, "observed_on": observed,
                    "candidate_count": len(identities),
                })
                continue
            valid_observations.append((observed, next(iter(identities))))
        if has_ambiguous_day:
            continue
        current = None
        for observed, identity in valid_observations:
            isin, series, code = identity
            if current and current["identity"] == identity:
                continue
            if current:
                previous = current["record"]
                records.append(EffectiveSecurityIdentity(
                    exchange, segment, symbol, previous.isin,
                    previous.effective_from, observed - timedelta(days=1),
                    "observed_daily_snapshot_inference",
                ))
            current = {
                "identity": identity,
                "record": EffectiveSecurityIdentity(
                    exchange, segment, symbol, isin, observed, None,
                    "observed_daily_snapshot_inference",
                ),
            }
        if current:
            records.append(current["record"])
    return {"records": records, "ambiguous_observations": ambiguous,
            "date_basis": "observed_daily_snapshot_inference"}


def resolve_effective_identity(records: Iterable[EffectiveSecurityIdentity],
                               exchange: str, symbol_or_code: str,
                               on_date: date) -> EffectiveSecurityIdentity:
    """Resolve a symbol on a date; fail closed if zero or multiple records match."""
    matches = [r for r in records
               if r.exchange.upper() == exchange.upper()
               and r.symbol_or_code.upper() == symbol_or_code.upper()
               and r.active_on(on_date)]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one effective security identity; found {len(matches)}")
    return matches[0]
