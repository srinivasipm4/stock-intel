"""Local SQLite store for immutable source records and processing audit."""
from __future__ import annotations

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
