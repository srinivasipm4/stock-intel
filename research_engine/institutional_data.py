"""NSE FII/FPI and DII daily cash-market activity.

This is market-level flow data, not stock-specific ownership. NSE labels the
published figures provisional and subject to custodial confirmation.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin

import requests

from .source_catalog import validate_official_download_url


NSE_FII_DII_API = "https://www.nseindia.com/api/fiidiiTradeReact"
NSE_FII_DII_PAGE = "https://www.nseindia.in/reports/fii-dii"


def _parse_date(value: str) -> date:
    raw = str(value or "").strip()
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unsupported FII/DII date: {raw!r}")


def _decimal(value, field: str) -> Decimal:
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, AttributeError):
        raise ValueError(f"Invalid FII/DII {field}: {value!r}")
    if not number.is_finite() or number < 0:
        raise ValueError(f"FII/DII {field} must be finite and non-negative")
    return number


def parse_fii_dii_activity(payload) -> dict:
    """Normalize NSE's JSON rows and verify buy - sell against reported net."""
    if isinstance(payload, dict):
        rows = payload.get("data") or payload.get("dataSet") or payload.get("records") or []
    else:
        rows = payload
    if not isinstance(rows, list):
        raise ValueError("Unexpected NSE FII/DII response schema")

    normalized = []
    seen = set()
    for item in rows:
        if not isinstance(item, dict):
            continue
        category_raw = str(item.get("category") or "").strip()
        category_lower = category_raw.lower()
        if "fii" in category_lower or "fpi" in category_lower:
            category = "FII_FPI"
        elif "dii" in category_lower:
            category = "DII"
        else:
            continue
        report_date = _parse_date(item.get("date") or item.get("tradingDate") or "")
        key = (report_date, category)
        if key in seen:
            raise ValueError(f"Duplicate NSE FII/DII category for {report_date}: {category}")
        seen.add(key)
        buy = _decimal(item.get("buyValue"), "buyValue")
        sell = _decimal(item.get("sellValue"), "sellValue")
        try:
            net = Decimal(str(item.get("netValue", "")).replace(",", "").strip())
        except (InvalidOperation, AttributeError):
            raise ValueError(f"Invalid NSE FII/DII netValue: {item.get('netValue')!r}")
        if not net.is_finite():
            raise ValueError("NSE FII/DII netValue must be finite")
        consistent = abs((buy - sell) - net) <= Decimal("0.02")
        normalized.append({
            "date": report_date.isoformat(),
            "category": category,
            "category_label": category_raw,
            "buy_value_inr_crore": float(buy),
            "sell_value_inr_crore": float(sell),
            "net_value_inr_crore": float(net),
            "net_reconciles": consistent,
            "source": "NSE_API_fiidiiTradeReact",
            "scope": "NSE_API_DEFAULT_SCOPE_UNVERIFIED",
            "scope_verified": False,
            "finality": "PROVISIONAL",
            "value_unit": "INR_CRORE",
            "market_level_only": True,
            "stock_specific": False,
        })

    if not normalized:
        raise ValueError("NSE FII/DII response contained no recognized FII/FPI or DII rows")
    dates = {row["date"] for row in normalized}
    if len(dates) != 1:
        raise ValueError(f"NSE FII/DII response mixes report dates: {sorted(dates)}")
    categories = {row["category"] for row in normalized}
    return {
        "rows": normalized,
        "date": next(iter(dates)),
        "categories_present": sorted(categories),
        "complete_categories": categories == {"FII_FPI", "DII"},
        "all_net_values_reconcile": all(row["net_reconciles"] for row in normalized),
        "finality": "PROVISIONAL",
        "market_level_only": True,
        "stock_specific": False,
        "scope_note": (
            "NSE publishes separate NSE-only and combined BSE/NSE/MSEI datasets; "
            "the default API endpoint's correspondence to either scope is unverified."
        ),
        "source_note": (
            "NSE states that FII/FPI and DII activity is provisional and subject "
            "to custodial confirmation; final FPI figures should be checked with NSDL/CDSL."
        ),
    }


def fetch_fii_dii_activity(*, session: requests.Session | None = None,
                           timeout: int = 30) -> dict:
    """Fetch the latest public NSE FII/DII API snapshot without guessing history."""
    own_session = session is None
    client = session or requests.Session()
    if own_session:
        client.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-IN,en;q=0.9",
            "Referer": NSE_FII_DII_PAGE,
        })
    current_url = NSE_FII_DII_API
    try:
        for _ in range(6):
            validate_official_download_url(current_url)
            response = client.get(current_url, timeout=timeout, allow_redirects=False)
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                response.close()
                if not location:
                    raise ValueError("NSE FII/DII redirect omitted its Location header")
                current_url = urljoin(current_url, location)
                continue
            try:
                response.raise_for_status()
                validate_official_download_url(response.url)
                payload = response.json()
            finally:
                response.close()
            parsed = parse_fii_dii_activity(payload)
            parsed["endpoint"] = current_url
            return parsed
        raise ValueError("NSE FII/DII API exceeded the maximum redirect count")
    finally:
        if own_session:
            client.close()
