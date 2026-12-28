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



def _coerce_identity_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def build_effective_security_history(snapshot_rows: Iterable[dict]) -> dict:
    """Prefer official exchange effective dates; infer only when unavailable.

    Conflicting same-day identities and overlapping official intervals are
    quarantined. Snapshot-inferred boundaries are explicitly labelled.
    """
    grouped = {}
    for row in snapshot_rows or []:
        observed = _coerce_identity_date(row.get("observed_on"))
        if not observed:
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
        effective_from = _coerce_identity_date(row.get("effective_from"))
        effective_to = _coerce_identity_date(row.get("effective_to"))
        # Trading series (EQ/BE/SM/ST) is a market classification, not a
        # distinct issuer/security identity. NSE can publish parallel SM/ST
        # rows for one SME listing; only an ISIN or exchange-code transition
        # should create a new effective identity.
        # NSE can assign separate instrument IDs to SM/ST series variants
        # for one ISIN. The ISIN is the security identity; the instrument ID
        # and series remain source metadata. BSE watchlist identity is its
        # numeric scrip code, so retain that code within the identity tuple.
        # The history bucket already includes BSE scrip code in
        # symbol_or_code, so ISIN alone is the security identity for both
        # exchanges. NSE series/instrument-token variants share that ISIN.
        identity = (isin,)
        grouped.setdefault(key, []).append({
            "observed_on": observed, "identity": identity,
            "effective_from": effective_from, "effective_to": effective_to,
            "date_basis": str(row.get("date_basis") or ""),
        })

    records, ambiguous = [], []
    for (exchange, segment, symbol), rows in sorted(grouped.items()):
        official = [row for row in rows if row["effective_from"] is not None]
        inferred = [row for row in rows if row["effective_from"] is None]
        if official:
            # Do not silently combine official intervals with an un-dated
            # identity transition for the same symbol.
            official_identities = {row["identity"] for row in official}
            inferred_identities = {row["identity"] for row in inferred}
            unverified_identities = inferred_identities - official_identities
            first_unverified_observation = None
            if unverified_identities:
                first_unverified_observation = min(
                    row["observed_on"] for row in inferred
                    if row["identity"] in unverified_identities
                )
                ambiguous.append({
                    "exchange": exchange, "segment": segment,
                    "symbol_or_code": symbol, "reason": "mixed_official_and_inferred_identities",
                    "candidate_count": len(unverified_identities),
                    "first_unverified_observation": first_unverified_observation,
                })
            by_identity = {}
            for row in official:
                by_identity.setdefault(row["identity"], []).append(row)
            ordered = []
            for identity, identity_rows in by_identity.items():
                merged = []
                for row in sorted(
                    identity_rows,
                    key=lambda item: (item["effective_from"], item["effective_to"] or date.max),
                ):
                    if merged:
                        previous_row = merged[-1]
                        previous_end = previous_row["effective_to"]
                        row_start = row["effective_from"]
                        if previous_end is None or row_start <= previous_end + timedelta(days=1):
                            if previous_end is None or row["effective_to"] is None:
                                previous_row["effective_to"] = None
                            else:
                                previous_row["effective_to"] = max(previous_end, row["effective_to"])
                            continue
                    merged.append(dict(row))
                ordered.extend(merged)
            ordered.sort(key=lambda row: (row["effective_from"], row["identity"]))
            conflict = False
            for index, row in enumerate(ordered):
                end = row["effective_to"]
                next_start = ordered[index + 1]["effective_from"] if index + 1 < len(ordered) else None
                if next_start and end and end >= next_start and ordered[index + 1]["identity"] != row["identity"]:
                    conflict = True
                    break
                if next_start and end is None and ordered[index + 1]["identity"] != row["identity"]:
                    end = next_start - timedelta(days=1)
                    basis = "official_start_inferred_end"
                elif (end is None and first_unverified_observation
                      and first_unverified_observation > row["effective_from"]):
                    end = first_unverified_observation - timedelta(days=1)
                    basis = "official_start_inferred_end_due_unverified_transition"
                else:
                    basis = row["date_basis"] or "official_exchange_effective_dates"
                if row["effective_to"] and row["effective_to"] < row["effective_from"]:
                    conflict = True
                    break
                records.append(EffectiveSecurityIdentity(
                    exchange, segment, symbol, row["identity"][0],
                    row["effective_from"], end, basis,
                ))
            if conflict:
                records = [
                    record for record in records
                    if not (record.exchange == exchange and record.segment == segment
                            and record.symbol_or_code == symbol)
                ]
                ambiguous.append({
                    "exchange": exchange, "segment": segment,
                    "symbol_or_code": symbol, "reason": "overlapping_or_invalid_official_intervals",
                    "candidate_count": len(ordered),
                })
            continue

        daily = {}
        for row in rows:
            daily.setdefault(row["observed_on"], set()).add(row["identity"])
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
                    exchange, segment, symbol, identity[0], observed, None,
                    "observed_daily_snapshot_inference",
                ),
            }
        if current:
            records.append(current["record"])
    bases = sorted({record.date_basis for record in records})
    return {
        "records": records,
        "ambiguous_observations": ambiguous,
        "date_basis": bases[0] if len(bases) == 1 else ("mixed" if bases else "none"),
    }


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
