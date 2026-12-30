"""Local SQLite store for immutable source records and processing audit."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone
from math import isfinite
from pathlib import Path


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS source_documents (
  document_id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  original_url TEXT NOT NULL,
  canonical_url TEXT NOT NULL,
  retrieved_at_utc TEXT NOT NULL,
  filing_date TEXT,
  reporting_period TEXT,
  reporting_basis TEXT,
  issuer_id TEXT,
  content_sha256 TEXT NOT NULL,
  UNIQUE(source, canonical_url, content_sha256)
);
CREATE TABLE IF NOT EXISTS security_master_snapshots (
  snapshot_id INTEGER PRIMARY KEY,
  exchange TEXT NOT NULL,
  segment TEXT NOT NULL,
  symbol TEXT NOT NULL,
  series TEXT NOT NULL DEFAULT '',
  scrip_code TEXT NOT NULL DEFAULT '',
  isin TEXT NOT NULL,
  observed_on TEXT NOT NULL,
  raw_fields_json TEXT NOT NULL,
  UNIQUE(exchange, segment, symbol, series, scrip_code, isin, observed_on)
);
CREATE INDEX IF NOT EXISTS idx_security_master_symbol_date
  ON security_master_snapshots(exchange, symbol, observed_on);
CREATE TABLE IF NOT EXISTS institutional_flow_snapshots (
  flow_id INTEGER PRIMARY KEY,
  report_date TEXT NOT NULL,
  category TEXT NOT NULL CHECK (category IN ('FII_FPI','DII')),
  buy_value_inr_crore REAL NOT NULL,
  sell_value_inr_crore REAL NOT NULL,
  net_value_inr_crore REAL NOT NULL,
  source TEXT NOT NULL,
  scope TEXT NOT NULL,
  scope_verified INTEGER NOT NULL CHECK (scope_verified IN (0,1)),
  finality TEXT NOT NULL,
  value_unit TEXT NOT NULL,
  fetched_at_utc TEXT NOT NULL,
  raw_json TEXT NOT NULL,
  UNIQUE(report_date, category, source, scope,
         buy_value_inr_crore, sell_value_inr_crore, net_value_inr_crore)
);
CREATE INDEX IF NOT EXISTS idx_institutional_flow_date
  ON institutional_flow_snapshots(report_date, category, fetched_at_utc);
CREATE TABLE IF NOT EXISTS articles (
  article_id INTEGER PRIMARY KEY,
  canonical_url TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  published_at_utc TEXT,
  source TEXT NOT NULL,
  content_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS article_matches (
  article_id INTEGER NOT NULL REFERENCES articles(article_id),
  issuer_id TEXT NOT NULL,
  match_method TEXT NOT NULL,
  verified INTEGER NOT NULL CHECK (verified IN (0,1)),
  PRIMARY KEY(article_id, issuer_id)
);
CREATE TABLE IF NOT EXISTS event_classifications (
  article_id INTEGER NOT NULL REFERENCES articles(article_id),
  event_type TEXT NOT NULL,
  treatment TEXT NOT NULL,
  rule_version TEXT NOT NULL,
  PRIMARY KEY(article_id, rule_version)
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(path))
    connection.executescript(SCHEMA)
    return connection


def insert_article(connection, *, canonical_url: str, title: str,
                   published_at_utc: str | None, source: str,
                   content_sha256: str = "") -> tuple[int, bool]:
    if not canonical_url or not title or not source:
        raise ValueError("canonical_url, title and source are required")
    cursor = connection.execute(
        "INSERT OR IGNORE INTO articles(canonical_url,title,published_at_utc,source,content_sha256) VALUES(?,?,?,?,?)",
        (canonical_url, title, published_at_utc, source, content_sha256),
    )
    connection.commit()
    row = connection.execute("SELECT article_id FROM articles WHERE canonical_url=?", (canonical_url,)).fetchone()
    return int(row[0]), cursor.rowcount == 1


def insert_security_master_snapshots(connection, rows: list[dict]) -> dict:
    """Persist dated security-master observations; never overwrite prior snapshots."""
    inserted = skipped = 0
    for row in rows or []:
        observed = row.get("observed_on")
        if hasattr(observed, "isoformat"):
            observed = observed.isoformat()
        else:
            observed = str(observed or "")[:10]
        exchange = str(row.get("exchange") or "").upper()
        segment = str(row.get("segment") or "").upper()
        symbol = str(row.get("symbol") or "").upper()
        isin = str(row.get("isin") or "").upper()
        if not all((exchange, segment, symbol, isin, observed)):
            skipped += 1
            continue
        raw_fields = dict(row.get("raw_fields") or {})
        effective_from = row.get("effective_from")
        effective_to = row.get("effective_to")
        if effective_from:
            raw_fields["_normalized_effective_from"] = (
                effective_from.isoformat() if hasattr(effective_from, "isoformat") else str(effective_from)[:10]
            )
        if effective_to:
            raw_fields["_normalized_effective_to"] = (
                effective_to.isoformat() if hasattr(effective_to, "isoformat") else str(effective_to)[:10]
            )
        default_basis = (
            "official_exchange_effective_dates" if effective_from
            else "observed_daily_snapshot_inference"
        )
        raw_fields["_date_basis"] = str(row.get("date_basis") or default_basis)
        cursor = connection.execute(
            """INSERT OR IGNORE INTO security_master_snapshots
               (exchange,segment,symbol,series,scrip_code,isin,observed_on,raw_fields_json)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                exchange, segment, symbol, str(row.get("series") or "").upper(),
                str(row.get("scrip_code") or ""), isin, observed,
                json.dumps(raw_fields, sort_keys=True, default=str),
            ),
        )
        inserted += max(cursor.rowcount, 0)
        if cursor.rowcount == 0:
            skipped += 1
    connection.commit()
    return {"inserted": inserted, "skipped": skipped}


def load_security_master_snapshots(connection, exchange: str, symbol: str) -> list[dict]:
    """Load immutable dated observations for effective-identity reconstruction."""
    rows = connection.execute(
        """SELECT exchange,segment,symbol,series,scrip_code,isin,observed_on,raw_fields_json
           FROM security_master_snapshots
           WHERE exchange=? AND symbol=? ORDER BY observed_on, series, isin""",
        (str(exchange).upper(), str(symbol).upper()),
    ).fetchall()
    result = []
    for row in rows:
        raw = json.loads(row[7])
        result.append({
            "exchange": row[0], "segment": row[1], "symbol": row[2],
            "series": row[3], "scrip_code": row[4], "isin": row[5],
            "observed_on": row[6], "raw_fields": raw,
            "effective_from": date.fromisoformat(raw["_normalized_effective_from"])
                if raw.get("_normalized_effective_from") else None,
            "effective_to": date.fromisoformat(raw["_normalized_effective_to"])
                if raw.get("_normalized_effective_to") else None,
            "date_basis": raw.get("_date_basis", "observed_daily_snapshot_inference"),
        })
    return result


def insert_institutional_flow_snapshots(connection, rows: list[dict]) -> dict:
    """Persist provisional FII/DII snapshots, retaining changed revisions."""
    inserted = skipped = 0
    for row in rows or []:
        category = str(row.get("category") or "").upper()
        report_date = str(row.get("date") or "")[:10]
        source = str(row.get("source") or "")
        scope = str(row.get("scope") or "")
        finality = str(row.get("finality") or "PROVISIONAL").upper()
        unit = str(row.get("value_unit") or "INR_CRORE")
        try:
            buy = float(row["buy_value_inr_crore"])
            sell = float(row["sell_value_inr_crore"])
            net = float(row["net_value_inr_crore"])
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        if (category not in {"FII_FPI", "DII"} or len(report_date) != 10
                or not source or not scope or finality != "PROVISIONAL"
                or unit != "INR_CRORE"
                or not all(isfinite(value) for value in (buy, sell, net))):
            skipped += 1
            continue
        fetched = str(row.get("fetched_at_utc") or datetime.now(timezone.utc).isoformat())
        cursor = connection.execute(
            """INSERT OR IGNORE INTO institutional_flow_snapshots
               (report_date,category,buy_value_inr_crore,sell_value_inr_crore,
                net_value_inr_crore,source,scope,scope_verified,finality,
                value_unit,fetched_at_utc,raw_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                report_date, category, buy, sell, net, source, scope,
                int(bool(row.get("scope_verified"))), finality, unit, fetched,
                json.dumps(row, sort_keys=True, default=str),
            ),
        )
        inserted += max(cursor.rowcount, 0)
        if cursor.rowcount == 0:
            skipped += 1
    connection.commit()
    return {"inserted": inserted, "skipped": skipped}


def load_institutional_flow_snapshots(connection, *, start_date=None, end_date=None) -> list[dict]:
    """Load all immutable FII/DII revisions for audit and trend construction."""
    clauses, params = [], []
    if start_date:
        clauses.append("report_date >= ?")
        params.append(str(start_date)[:10])
    if end_date:
        clauses.append("report_date <= ?")
        params.append(str(end_date)[:10])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = connection.execute(
        """SELECT report_date,category,buy_value_inr_crore,sell_value_inr_crore,
                  net_value_inr_crore,source,scope,scope_verified,finality,
                  value_unit,fetched_at_utc,raw_json
           FROM institutional_flow_snapshots""" + where +
        " ORDER BY report_date, category, fetched_at_utc",
        params,
    ).fetchall()
    return [{
        "date": row[0], "category": row[1],
        "buy_value_inr_crore": row[2], "sell_value_inr_crore": row[3],
        "net_value_inr_crore": row[4], "source": row[5], "scope": row[6],
        "scope_verified": bool(row[7]), "finality": row[8],
        "value_unit": row[9], "fetched_at_utc": row[10],
        "raw": json.loads(row[11]),
    } for row in rows]


def load_security_master_universe(connection, exchange: str, observed_on=None) -> list[dict]:
    """Load a complete dated NSE or BSE security-master snapshot for exact crosswalks."""
    clauses = ["exchange=?"]
    params = [str(exchange).upper()]
    if observed_on:
        clauses.append("observed_on=?")
        params.append(str(observed_on)[:10])
    rows = connection.execute(
        """SELECT exchange,segment,symbol,series,scrip_code,isin,observed_on,raw_fields_json
           FROM security_master_snapshots WHERE """ + " AND ".join(clauses) +
        " ORDER BY symbol, isin, series",
        params,
    ).fetchall()
    result = []
    for row in rows:
        raw = json.loads(row[7])
        result.append({
            "exchange": row[0], "segment": row[1], "symbol": row[2],
            "series": row[3], "scrip_code": row[4], "isin": row[5],
            "observed_on": row[6],
            "effective_from": date.fromisoformat(raw["_normalized_effective_from"])
                if raw.get("_normalized_effective_from") else None,
            "effective_to": date.fromisoformat(raw["_normalized_effective_to"])
                if raw.get("_normalized_effective_to") else None,
            "date_basis": raw.get("_date_basis", "observed_daily_snapshot_inference"),
            "company_name": (
                raw.get("company_name") or raw.get("scrip_name")
                or raw.get("FinInstrmNm") or raw.get("name") or ""
            ),
            "raw_fields": raw,
        })
    return result
