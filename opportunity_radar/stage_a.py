"""Stage A primitives for an isolated all-market NSE/BSE Opportunity Radar.

No Google Sheets, Telegram, production Stock Intelligence imports, or AI calls.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Iterable


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").strip().lower())


def _pick(row: dict[str, str], *names: str) -> str:
    indexed = {_key(k): (v or "").strip() for k, v in row.items()}
    for name in names:
        value = indexed.get(_key(name), "")
        if value:
            return value
    return ""


@dataclass(frozen=True)
class Listing:
    exchange: str
    symbol: str
    company_name: str
    isin: str
    series: str = ""
    security_type: str = ""
    exchange_code: str = ""

    @property
    def identity_key(self) -> str:
        return self.isin.upper() if self.isin else f"{self.exchange}:{self.symbol}".upper()


def parse_nse_equity_master(csv_text: str) -> list[Listing]:
    """Parse NSE EQUITY_L-style CSV; retain series so downstream can filter explicitly."""
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValueError("NSE master CSV has no header")
    out: list[Listing] = []
    for row in reader:
        symbol = _pick(row, "SYMBOL")
        name = _pick(row, "NAME OF COMPANY", "NAME_OF_COMPANY", "COMPANY NAME")
        isin = _pick(row, "ISIN NUMBER", "ISIN", "ISIN_CODE")
        series = _pick(row, " SERIES", "SERIES")
        if not symbol or not name:
            continue
        out.append(Listing("NSE", symbol, name, isin, series, "EQUITY", symbol))
    if not out:
        raise ValueError("NSE master parsed zero securities; refusing empty universe")
    return out


def parse_bse_scrip_master(csv_text: str) -> list[Listing]:
    """Parse documented BSE scrip-master CSV layouts; keep equity securities only."""
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValueError("BSE master CSV has no header")
    out: list[Listing] = []
    for row in reader:
        code = _pick(row, "Scrip Code", "SC_CODE", "SCRIP_CD", "SCRIP CODE")
        symbol = _pick(row, "Instrument Code", "SC_ID", "SCRIP ID", "SYMBOL")
        name = _pick(row, "Scrip Name", "SC_NAME", "SECURITY NAME", "NAME")
        isin = _pick(row, "ISIN CODE", "ISIN", "ISIN_CODE")
        sec_type = _pick(row, "Security Type Flag", "SECURITY_TYPE", "SECURITY TYPE")
        if sec_type and sec_type.upper() not in {"EQ", "EQUITY", "E"}:
            continue
        if not code or not name:
            continue
        out.append(Listing("BSE", symbol or code, name, isin, "", sec_type or "EQ", code))
    if not out:
        raise ValueError("BSE master parsed zero equity securities; refusing empty universe")
    return out


def merge_listings(listings: Iterable[Listing]) -> list[dict[str, object]]:
    """Group cross-listed securities by ISIN; never merge on company-name similarity."""
    grouped: dict[str, list[Listing]] = {}
    for item in listings:
        grouped.setdefault(item.identity_key, []).append(item)
    companies: list[dict[str, object]] = []
    for identity, rows in sorted(grouped.items()):
        isins = {r.isin.upper() for r in rows if r.isin}
        if len(isins) > 1:
            raise ValueError(f"conflicting ISINs for identity {identity}")
        companies.append({
            "identity_key": identity,
            "isin": next(iter(isins), ""),
            "company_names": sorted({r.company_name for r in rows}),
            "listings": [asdict(r) for r in sorted(rows, key=lambda x: (x.exchange, x.symbol))],
            "exchanges": sorted({r.exchange for r in rows}),
        })
    return companies


@dataclass(frozen=True)
class NewsItem:
    source: str
    source_url: str
    title: str
    article_url: str
    published_at: str
    content_hash: str


def parse_rss(xml_text: str, source: str, source_url: str) -> list[NewsItem]:
    """Parse RSS 2.0/Atom headline metadata; source identity is retained."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid feed XML from {source}") from exc
    items: list[NewsItem] = []
    nodes = root.findall(".//item")
    if not nodes:
        nodes = root.findall(".//{http://www.w3.org/2005/Atom}entry")
    for node in nodes:
        def child_text(*tags: str) -> str:
            for tag in tags:
                found = node.find(tag)
                if found is not None and found.text:
                    return found.text.strip()
            return ""
        title = child_text("title", "{http://www.w3.org/2005/Atom}title")
        link = child_text("link")
        if not link:
            atom_link = node.find("{http://www.w3.org/2005/Atom}link")
            if atom_link is not None:
                link = atom_link.attrib.get("href", "")
        published = child_text("pubDate", "published", "updated",
                               "{http://www.w3.org/2005/Atom}published",
                               "{http://www.w3.org/2005/Atom}updated")
        if not title or not link:
            continue
        normalized_time = ""
        if published:
            try:
                dt = parsedate_to_datetime(published)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                normalized_time = dt.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError, OverflowError):
                try:
                    normalized_time = datetime.fromisoformat(published.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
                except ValueError:
                    normalized_time = ""
        digest = hashlib.sha256((title.casefold().strip() + "|" + link.strip()).encode()).hexdigest()
        items.append(NewsItem(source, source_url, title, link, normalized_time, digest))
    return items
