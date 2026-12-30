"""Effective-dated NSE/BSE security-master parsing and watchlist reconciliation."""
from __future__ import annotations

import csv
import gzip
import io
import re
from datetime import date, datetime, timezone
from dateutil import parser as date_parser


ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")


def is_valid_isin(value: str) -> bool:
    """Validate ISIN shape and ISO 6166 Luhn check digit."""
    isin = str(value or "").strip().upper()
    if not ISIN_RE.fullmatch(isin):
        return False
    expanded = "".join(str(ord(char) - 55) if char.isalpha() else char for char in isin)
    checksum = 0
    for index, char in enumerate(reversed(expanded)):
        digit = int(char)
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        checksum += digit
    return checksum % 10 == 0


def _first(row, names):
    mapping = {str(k).strip().lower(): v for k, v in row.items()}
    for name in names:
        value = mapping.get(name.lower())
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _parse_date(value):
    raw = str(value or "").strip()
    if not raw or raw == "0":
        return None
    # NSE MII security-master date fields are often Unix epoch seconds.
    if raw.isdigit() and len(raw) >= 9:
        try:
            timestamp = int(raw)
            if abs(timestamp) >= 100_000_000_000:
                timestamp = timestamp / 1000
            return datetime.fromtimestamp(timestamp, tz=timezone.utc).date()
        except (ValueError, OverflowError, OSError):
            return None
    try:
        return date_parser.parse(raw, dayfirst=True, fuzzy=False).date()
    except (ValueError, TypeError, OverflowError):
        return None


def parse_security_master_csv(payload: bytes, exchange: str,
                              as_of_date: date | None = None) -> list[dict]:
    """Parse NSE MII CSV/CSV.GZ security master using its actual header delimiter."""
    raw = gzip.decompress(payload) if payload[:2] == b"\x1f\x8b" else payload
    text = raw.decode("utf-8-sig", errors="replace")
    first_line = next((line for line in text.splitlines() if line.strip()), "")
    delimiters = (",", "|", ";", "\t")
    delimiter = max(delimiters, key=lambda item: first_line.count(item))
    if first_line.count(delimiter) == 0:
        try:
            delimiter = csv.Sniffer().sniff(text[:8192], delimiters="," + "|" + ";" + "\t").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    output = []
    for row in reader:
        symbol = _first(row, ("TckrSymb", "TCKR_SYMB", "SYMBOL", "Symbol", "SC_NAME", "SecurityName")).upper()
        code = _first(row, ("FinInstrmId", "SC_CODE", "SCRIP_CD", "SecurityCode", "ScripCode"))
        series = _first(row, ("SctySrs", "SCTY_SRS", "SERIES", "Series")).upper()
        isin_raw = _first(row, ("ISIN", "ISIN_CODE", "ISINCode")).upper()
        isin_valid = is_valid_isin(isin_raw)
        isin = isin_raw if isin_valid else ""
        start = _parse_date(_first(row, (
            "FinInstrmActlStartDt", "SctyActlStartDt", "TradgStartDt",
            "ListgDt", "ListingDate", "ListDt", "EffectiveFrom",
        )))
        end = _parse_date(_first(row, (
            "FinInstrmActlEndDt", "SctyActlEndDt", "LstTrdngDt",
            "RmvlDt", "DelistingDate", "EffectiveTo",
        )))
        segment = "SME" if series in {"SM", "ST"} else "EQUITY"
        output.append({
            "exchange": exchange.upper(), "symbol": symbol, "scrip_code": code,
            "series": series, "segment": segment, "isin": isin,
            "isin_raw": isin_raw, "isin_valid": isin_valid,
            "effective_from": start, "effective_to": end,
            "observed_on": as_of_date,
            "is_deleted": _first(row, ("DelFlg", "DeleteFlag")).upper() == "Y",
            "normal_market_status_raw": _first(row, ("SctyStsNrmlMkt",)),
            "normal_market_eligibility_raw": _first(row, ("ElgbltyNrmlMkt",)),
            "trading_permitted_raw": _first(row, ("TradgPrtd",)),
            "raw_fields": {str(k): str(v) for k, v in row.items()},
        })
    return output


def reconcile_watchlist_security(row: dict, master_rows: list[dict]) -> dict:
    """Match only by exchange-native security identifiers, fail closed on ambiguity."""
    from .identifiers import parse_watchlist_code
    key = parse_watchlist_code(row.get("CODE", ""))
    if key.exchange == "BSE":
        matches = [item for item in master_rows
                   if item.get("exchange") == "BSE"
                   and str(item.get("scrip_code", "")).lstrip("0") == key.symbol_or_code.lstrip("0")]
    else:
        matches = [item for item in master_rows
                   if item.get("exchange") == "NSE"
                   and item.get("symbol", "").upper() == key.symbol_or_code
                   and item.get("segment") == key.segment]
    if not matches:
        return {"status": "not_found", "watchlist_code": row.get("CODE"),
                "security": None, "candidate_count": 0}

    # NSE may publish SM and ST rows with separate instrument IDs for one
    # ISIN. Treat a valid ISIN as the NSE identity and retain series/IDs as
    # metadata. BSE identities remain tied to their numeric scrip code.
    identities = {}
    invalid_nse_isin_rows = []
    for item in matches:
        isin = str(item.get("isin") or "").strip().upper()
        code = str(item.get("scrip_code") or "").strip().lstrip("0")
        if key.exchange == "NSE" and not is_valid_isin(isin):
            invalid_nse_isin_rows.append(item)
            continue
        if key.exchange == "NSE":
            identity_key = (isin, "")
        else:
            identity_key = (isin, code)
        if identity_key not in identities:
            identities[identity_key] = dict(item)
            identities[identity_key]["series_variants"] = []
            identities[identity_key]["instrument_id_variants"] = []
        series = str(item.get("series") or "").strip().upper()
        if series and series not in identities[identity_key]["series_variants"]:
            identities[identity_key]["series_variants"].append(series)
        if code and code not in identities[identity_key]["instrument_id_variants"]:
            identities[identity_key]["instrument_id_variants"].append(code)

    if invalid_nse_isin_rows:
        return {
            "status": "unverified" if not identities else "ambiguous",
            "watchlist_code": row.get("CODE"), "security": None,
            "candidate_count": len(identities) + len(invalid_nse_isin_rows),
            "reason": "NSE master contains rows without a valid ISIN",
        }
    if len(identities) == 1:
        security = next(iter(identities.values()))
        security["series_variants"].sort()
        security["instrument_id_variants"].sort()
        return {"status": "matched", "watchlist_code": row.get("CODE"),
                "security": security, "candidate_count": 1}
    return {"status": "ambiguous", "watchlist_code": row.get("CODE"),
            "security": None, "candidate_count": len(identities)}


def audit_watchlist_against_master(watchlist_rows: list[dict],
                                   master_rows: list[dict]) -> dict:
    results = [reconcile_watchlist_security(row, master_rows)
               for row in watchlist_rows if str(row.get("CODE", "")).strip()]
    counts = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    return {"total": len(results), "counts": counts, "results": results,
            "coverage_pct": round(100 * counts.get("matched", 0) / len(results), 2) if results else 0.0}
