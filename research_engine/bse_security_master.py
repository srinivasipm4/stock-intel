"""Manual BSE scrip-master parsing and exact NSE/BSE ISIN crosswalks.

BSE source files are user-downloaded; this module deliberately performs no
automated BSE network access. Crosswalks use ISIN equality only.
"""
from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from datetime import date


ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")


def _norm_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").strip().lower()).strip()


def parse_bse_security_master_csv(payload: bytes | str, observed_on: date,
                                  source_file: str = "") -> dict:
    """Parse BSE_EQ_SCRIP_DDMMYYYY.csv or its documented positional format."""
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else str(payload)
    if not text.strip():
        raise ValueError("BSE security master is empty")
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;|\t")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if not rows:
        raise ValueError("BSE security master contains no rows")

    header = [_norm_header(value) for value in rows[0]]
    aliases = {
        "scrip_code": {"scrip code", "security code"},
        "instrument_code": {"instrument code", "security id", "symbol"},
        "group": {"group name", "group"},
        "scrip_name": {"scrip name", "security name", "company name"},
        "isin": {"isin code", "isin"},
        "security_type": {"security type flag", "security type"},
    }
    header_map = {}
    for field, names in aliases.items():
        matches = [index for index, name in enumerate(header) if name in names]
        if matches:
            header_map[field] = matches[0]
    has_header = {"scrip_code", "isin"}.issubset(header_map)
    if has_header:
        data_rows = rows[1:]
        indexes = header_map
    else:
        # BSE's documented positional layout: code, instrument, group, name,
        # ISIN, lot, face value, security type flag.
        data_rows = rows
        indexes = {
            "scrip_code": 0, "instrument_code": 1, "group": 2,
            "scrip_name": 3, "isin": 4, "security_type": 7,
        }

    records, invalid, non_equity = [], [], 0
    for line_number, row in enumerate(data_rows, start=2 if has_header else 1):
        if not row or not any(str(value).strip() for value in row):
            continue
        def field(name):
            index = indexes.get(name)
            return str(row[index]).strip() if index is not None and index < len(row) else ""
        code = field("scrip_code")
        isin = field("isin").upper()
        security_type = field("security_type").upper()
        if security_type and security_type not in {"EQ", "EQUITY"}:
            non_equity += 1
            continue
        if not code.isdigit() or not ISIN_RE.fullmatch(isin):
            invalid.append({"line": line_number, "scrip_code": code, "isin": isin})
            continue
        raw_fields = {
            "scrip_code": code, "instrument_code": field("instrument_code").upper(),
            "group": field("group").upper(), "scrip_name": field("scrip_name"),
            "isin": isin, "security_type": security_type or "EQ_UNSPECIFIED",
        }
        records.append({
            "exchange": "BSE",
            "segment": "EQUITY",
            "scrip_code": code,
            "symbol": raw_fields["instrument_code"],
            "series": raw_fields["group"],
            "group": raw_fields["group"],
            "company_name": raw_fields["scrip_name"],
            "isin": isin,
            "security_type": security_type or "EQ_UNSPECIFIED",
            "observed_on": observed_on.isoformat(),
            "date_basis": "observed_manual_bse_security_master",
            "source_file": source_file,
            "raw_fields": raw_fields,
        })
    if not records:
        raise ValueError("BSE security master produced no valid equity records")
    by_isin = defaultdict(set)
    for record in records:
        by_isin[record["isin"]].add(record["scrip_code"])
    duplicate_isins = sorted(isin for isin, codes in by_isin.items() if len(codes) > 1)
    return {
        "records": records,
        "row_count": len(records),
        "invalid_rows": invalid,
        "non_equity_rows_skipped": non_equity,
        "duplicate_isins": duplicate_isins,
        "observed_on": observed_on.isoformat(),
        "source_file": source_file,
    }


def build_exchange_identifier_crosswalk(nse_rows: list[dict],
                                        bse_rows: list[dict]) -> dict:
    """Join NSE symbols to BSE scrip codes by ISIN; never fuzzy-match names."""
    nse_by_isin, bse_by_isin = defaultdict(list), defaultdict(list)
    for row in nse_rows or []:
        isin = str(row.get("isin") or "").strip().upper()
        symbol = str(row.get("symbol") or row.get("symbol_or_code") or "").strip().upper()
        if isin and ISIN_RE.fullmatch(isin) and symbol:
            nse_by_isin[isin].append(row)
    for row in bse_rows or []:
        isin = str(row.get("isin") or "").strip().upper()
        code = str(row.get("scrip_code") or "").strip()
        if isin and ISIN_RE.fullmatch(isin) and code.isdigit():
            bse_by_isin[isin].append(row)

    matches, ambiguous, nse_unmatched, bse_unmatched, date_mismatches = [], [], [], [], []
    all_isins = set(nse_by_isin) | set(bse_by_isin)
    for isin in sorted(all_isins):
        nse_symbols = {
            str(row.get("symbol") or row.get("symbol_or_code") or "").strip().upper()
            for row in nse_by_isin.get(isin, [])
        }
        bse_codes = {str(row.get("scrip_code") or "").strip() for row in bse_by_isin.get(isin, [])}
        if not nse_symbols:
            bse_unmatched.append({"isin": isin, "bse_scrip_codes": sorted(bse_codes)})
        elif not bse_codes:
            nse_unmatched.append({"isin": isin, "nse_symbols": sorted(nse_symbols)})
        elif len(nse_symbols) != 1 or len(bse_codes) != 1:
            ambiguous.append({
                "isin": isin, "nse_symbols": sorted(nse_symbols),
                "bse_scrip_codes": sorted(bse_codes),
            })
        else:
            nse = nse_by_isin[isin][0]
            bse = bse_by_isin[isin][0]
            nse_dates = {str(row.get("observed_on") or "") for row in nse_by_isin[isin] if row.get("observed_on")}
            bse_dates = {str(row.get("observed_on") or "") for row in bse_by_isin[isin] if row.get("observed_on")}
            nse_date = sorted(nse_dates)[0] if nse_dates else ""
            bse_date = sorted(bse_dates)[0] if bse_dates else ""
            dates_aligned = (
                len(nse_dates) <= 1 and len(bse_dates) <= 1
                and (not nse_dates or not bse_dates or nse_dates == bse_dates)
            )
            match = {
                "isin": isin,
                "nse_symbol": next(iter(nse_symbols)),
                "bse_scrip_code": next(iter(bse_codes)),
                "bse_symbol": str(bse.get("symbol") or "").upper(),
                "company_name": str(nse.get("company_name") or bse.get("company_name") or ""),
                "nse_observed_on": nse_date,
                "bse_observed_on": bse_date,
                "nse_observed_dates": sorted(nse_dates),
                "bse_observed_dates": sorted(bse_dates),
                "observation_dates_aligned": dates_aligned,
                "identity_basis": "exact_isin_cross_exchange",
                "bse_entity_id_for_xbrl": next(iter(bse_codes)),
            }
            matches.append(match)
            if not dates_aligned:
                date_mismatches.append({
                    "isin": isin, "nse_observed_on": nse_date,
                    "bse_observed_on": bse_date,
                })
    complete = not ambiguous and not nse_unmatched and not bse_unmatched and not date_mismatches
    return {
        "matches": matches,
        "ambiguous": ambiguous,
        "nse_unmatched": nse_unmatched,
        "bse_unmatched": bse_unmatched,
        "date_mismatches": date_mismatches,
        "status": "COMPLETE" if complete else "INCOMPLETE",
        "match_count": len(matches),
        "note": "Exact ISIN joins only. Company names are descriptive and are never used as a fuzzy join key. Observation dates must align for COMPLETE status.",
    }
