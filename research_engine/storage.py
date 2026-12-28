"""Local SQLite store for immutable source records and processing audit."""
from __future__ import annotations

import json
import sqlite3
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
        cursor = connection.execute(
            """INSERT OR IGNORE INTO security_master_snapshots
               (exchange,segment,symbol,series,scrip_code,isin,observed_on,raw_fields_json)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                exchange, segment, symbol, str(row.get("series") or "").upper(),
                str(row.get("scrip_code") or ""), isin, observed,
                json.dumps(row.get("raw_fields") or {}, sort_keys=True, default=str),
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
    return [{
        "exchange": row[0], "segment": row[1], "symbol": row[2],
        "series": row[3], "scrip_code": row[4], "isin": row[5],
        "observed_on": row[6], "raw_fields": json.loads(row[7]),
    } for row in rows]
