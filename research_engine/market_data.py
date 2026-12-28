"""Read-only parsers for NSE UDiFF/SME and BSE equity bhavcopy files."""
from __future__ import annotations

import csv
import io
import math
import re
import zipfile
from datetime import date
from typing import Iterable

from dateutil import parser as date_parser

from .identifiers import SecurityKey, security_match


ALIASES = {
    "symbol": ("TckrSymb", "SYMBOL", "scrip", "SC_NAME", "security"),
    "series": ("SctySrs", "SERIES", "series"),
    "scrip_code": ("SctySrs", "SC_CODE", "scrip_code", "SecurityCode"),
    "isin": ("ISIN", "ISIN_CODE", "ISINCode"),
    "trade_date": ("TradDt", "BizDt", "DATE1", "Date", "TRADDT"),
    "open": ("OpnPric", "OPEN", "Open", "OPEN_PRICE", "OPENPRICE"),
    "high": ("HghPric", "HIGH", "High", "HIGH_PRICE", "HIGHPRICE"),
    "low": ("LwPric", "LOW", "Low", "LOW_PRICE", "LOWPRICE"),
    "close": ("ClsPric", "CLOSE", "Close", "CLOSE_PRICE", "CLOSEPRICE"),
    "volume": ("TtlTradgVol", "TOTTRDQTY", "NO_OF_SHRS", "Volume", "TTL_TRD_QNTY", "TOTAL_TRADED_QUANTITY"),
    "delivery_qty": ("DlvryQty", "DELIV_QTY", "DeliverableQty"),
    "delivery_pct": ("DlvryToTradedQty", "DELIV_PER", "DeliveryPercent", "DELIVERY_PERCENT"),
}


def _field(row: dict, aliases: tuple[str, ...]) -> str:
    lookup = {str(k).strip().lower(): v for k, v in row.items()}
    for alias in aliases:
        value = lookup.get(alias.lower())
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _number(value: str):
    if value is None or str(value).strip() in {"", "-", "NA", "N/A"}:
        return None
    try:
        result = float(str(value).replace(",", "").strip())
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _date(value: str) -> date | None:
    if not value:
        return None
    try:
        return date_parser.parse(value, dayfirst=True, fuzzy=False).date()
    except (ValueError, OverflowError, TypeError):
        return None


def normalize_bhavcopy_row(row: dict, exchange: str, source_name: str = "") -> dict:
    """Normalise common NSE UDiFF, NSE SME, and BSE equity column names."""
    ex = exchange.upper()
    raw_symbol = _field(row, ALIASES["symbol"])
    raw_series = _field(row, ALIASES["series"]).upper()
    raw_scrip = _field(row, ("FinInstrmId", "SC_CODE", "SCRIP_CD", "scrip_code", "SecurityCode"))
    if ex == "BSE":
        symbol, scrip_code, segment = raw_symbol, raw_scrip or raw_symbol, "EQUITY"
    else:
        symbol, scrip_code = raw_symbol.upper(), ""
        segment = "SME" if raw_series in {"SM", "ST"} else "EQUITY"
    return {
        "exchange": ex,
        "segment": segment,
        "symbol": symbol,
        "scrip_code": scrip_code,
        "series": raw_series,
        "isin": _field(row, ALIASES["isin"]).upper(),
        "trade_date": _date(_field(row, ALIASES["trade_date"])),
        "open": _number(_field(row, ALIASES["open"])),
        "high": _number(_field(row, ALIASES["high"])),
        "low": _number(_field(row, ALIASES["low"])),
        "close": _number(_field(row, ALIASES["close"])),
        "volume": _number(_field(row, ALIASES["volume"])),
        "delivery_qty": _number(_field(row, ALIASES["delivery_qty"])),
        "delivery_pct": _number(_field(row, ALIASES["delivery_pct"])),
        "source": source_name,
        "raw_fields": {str(k): str(v) for k, v in row.items()},
    }


def validate_eod_row(record: dict) -> tuple[bool, list[str]]:
    errors = []
    if record.get("trade_date") is None:
        errors.append("missing_or_invalid_trade_date")
    for field in ("open", "high", "low", "close"):
        value = record.get(field)
        if value is None or value <= 0:
            errors.append(f"invalid_{field}")
    if record.get("volume") is None or record["volume"] < 0:
        errors.append("invalid_volume")
    low, high = record.get("low"), record.get("high")
    if low is not None and high is not None and low > high:
        errors.append("low_exceeds_high")
    open_price, close_price = record.get("open"), record.get("close")
    if high is not None and any(v is not None and v > high for v in (open_price, close_price)):
        errors.append("high_below_open_or_close")
    if low is not None and any(v is not None and v < low for v in (open_price, close_price)):
        errors.append("low_above_open_or_close")
    if record.get("delivery_qty") is not None and record.get("volume") is not None:
        if record["delivery_qty"] > record["volume"]:
            errors.append("delivery_exceeds_traded_volume")
    if record.get("delivery_pct") is not None:
        if not 0 <= record["delivery_pct"] <= 100:
            errors.append("delivery_pct_out_of_range")
    return not errors, errors


def parse_bhavcopy_csv(payload: bytes | str, exchange: str, source_name: str = "") -> list[dict]:
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else str(payload)
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;|\t")
    except csv.Error:
        dialect = csv.excel
    rows = csv.DictReader(io.StringIO(text), dialect=dialect)
    return [normalize_bhavcopy_row(row, exchange, source_name) for row in rows]


def parse_bhavcopy_zip(payload: bytes, exchange: str, source_name: str = "") -> list[dict]:
    output = []
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = [n for n in archive.namelist() if n.lower().endswith(".csv")]
        if not members:
            raise ValueError("ZIP contains no CSV files")
        if sum(archive.getinfo(name).file_size for name in members) > 250 * 1024 * 1024:
            raise ValueError("ZIP CSV content exceeds 250 MiB safety limit")
        for member in members:
            output.extend(parse_bhavcopy_csv(archive.read(member), exchange, f"{source_name}:{member}"))
    return output


def select_security_records(records: Iterable[dict], key: SecurityKey) -> dict:
    candidates = [row for row in records if security_match(row, key)]
    valid, invalid = [], []
    for row in candidates:
        ok, errors = validate_eod_row(row)
        (valid if ok else invalid).append((row, errors))
    # One row per security/date is expected. Do not silently choose between
    # duplicate series/ISIN rows; caller must resolve ambiguity.
    by_date = {}
    for row, _ in valid:
        by_date.setdefault(row["trade_date"], []).append(row)
    duplicates = {str(day): rows for day, rows in by_date.items() if len(rows) > 1}
    return {
        "valid": [rows[0] for day, rows in by_date.items() if len(rows) == 1],
        "invalid": [{"row": row, "errors": errors} for row, errors in invalid],
        "ambiguous_dates": duplicates,
        "candidate_count": len(candidates),
    }



def _security_day_key(row: dict) -> tuple:
    identity = row.get("scrip_code") if row.get("exchange") == "BSE" else row.get("symbol")
    return (row.get("exchange"), identity, row.get("isin"), row.get("trade_date"))


def enrich_with_delivery(bhavcopy_rows: list[dict], delivery_rows: list[dict]) -> dict:
    """Join separate delivery files without guessing ambiguous security rows."""
    index = {}
    for row in delivery_rows:
        index.setdefault(_security_day_key(row), []).append(row)
    output, missing, ambiguous = [], [], []
    for original in bhavcopy_rows:
        key = _security_day_key(original)
        candidates = index.get(key, [])
        record = dict(original)
        if len(candidates) == 1:
            delivery = candidates[0]
            record["delivery_qty"] = delivery.get("delivery_qty")
            record["delivery_pct"] = delivery.get("delivery_pct")
            if record.get("delivery_pct") is None and record.get("volume") and record.get("delivery_qty") is not None:
                record["delivery_pct"] = 100.0 * record["delivery_qty"] / record["volume"]
            record["delivery_status"] = "matched"
        elif len(candidates) > 1:
            ambiguous.append({"key": key, "count": len(candidates)})
            record["delivery_status"] = "ambiguous"
        else:
            missing.append(key)
            record["delivery_status"] = "not_available"
        output.append(record)
    return {"rows": output, "missing": missing, "ambiguous": ambiguous}
