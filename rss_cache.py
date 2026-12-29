"""Shared conditional RSS retrieval and canonical URL deduplication.

The SQLite file is an acceleration cache only. Google Sheets remains the
authoritative archive/processing state. No retry is performed here: callers
retain their existing bounded retry rules, and HTTP 429 is never retried.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


DEFAULT_CACHE_PATH = ".cache/stock-intel/rss.sqlite3"


@dataclass
class CachedFeedResponse:
    """Minimal Response-compatible wrapper for a body restored after HTTP 304."""

    content: bytes
    status_code: int = 200
    headers: dict[str, str] | None = None
    url: str = ""
    from_cache: bool = True
    not_modified: bool = True

    def raise_for_status(self) -> None:
        return None


class FeedCacheMiss(RuntimeError):
    """The server returned 304 but no corresponding cached representation exists."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _cache_path(cache_path: str | os.PathLike[str] | None = None) -> Path:
    raw = cache_path or os.environ.get("RSS_CACHE_DB") or DEFAULT_CACHE_PATH
    path = Path(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _connect(cache_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    connection = sqlite3.connect(str(_cache_path(cache_path)), timeout=10)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS feed_cache (
            cache_key TEXT PRIMARY KEY,
            feed_name TEXT NOT NULL,
            request_url TEXT NOT NULL,
            etag TEXT,
            last_modified TEXT,
            body BLOB NOT NULL,
            content_sha256 TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            checked_at TEXT NOT NULL
        )
        """
    )
    connection.commit()
    return connection


def _request_key(feed_name: str, url: str, params: dict[str, Any] | None) -> str:
    request_identity = json.dumps(
        {"feed_name": str(feed_name), "url": str(url), "params": params or {}},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(request_identity.encode("utf-8")).hexdigest()


def fetch_feed(
    session: Any,
    feed_name: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    timeout: int | float = 20,
    cache_path: str | os.PathLike[str] | None = None,
):
    """GET one RSS/Atom/XML feed with ETag and Last-Modified validation.

    A fresh HTTP 200 body is stored. A 304 reuses the stored bytes. Other
    statuses are returned untouched for the caller to handle. In particular,
    429 is never retried and is never converted to a cached success.
    """
    key = _request_key(feed_name, url, params)
    connection = _connect(cache_path)
    try:
        row = connection.execute(
            """
            SELECT etag, last_modified, body
            FROM feed_cache WHERE cache_key = ?
            """,
            (key,),
        ).fetchone()
    finally:
        connection.close()

    request_headers = dict(headers or {})
    if row:
        etag, last_modified, _cached_body = row
        if etag:
            request_headers["If-None-Match"] = etag
        if last_modified:
            request_headers["If-Modified-Since"] = last_modified

    response = session.get(
        url,
        headers=request_headers,
        params=params,
        timeout=timeout,
    )

    if response.status_code == 304:
        if not row or not row[2]:
            raise FeedCacheMiss(
                f"{feed_name}: HTTP 304 received but no cached feed body exists"
            )
        connection = _connect(cache_path)
        try:
            connection.execute(
                "UPDATE feed_cache SET checked_at = ? WHERE cache_key = ?",
                (_utc_now(), key),
            )
            connection.commit()
        finally:
            connection.close()
        return CachedFeedResponse(
            content=bytes(row[2]),
            status_code=200,
            headers=dict(getattr(response, "headers", {}) or {}),
            url=str(getattr(response, "url", url) or url),
        )

    if response.status_code == 200 and response.content:
        response_headers = getattr(response, "headers", {}) or {}
        etag = response_headers.get("ETag") or response_headers.get("etag")
        last_modified = (
            response_headers.get("Last-Modified")
            or response_headers.get("last-modified")
        )
        # Mocked/test transports may expose non-string header sentinels. Only
        # real HTTP header strings are valid SQLite metadata values.
        etag = etag if isinstance(etag, str) and etag else None
        last_modified = (
            last_modified if isinstance(last_modified, str) and last_modified else None
        )
        body = bytes(response.content)
        now = _utc_now()
        connection = _connect(cache_path)
        try:
            connection.execute(
                """
                INSERT INTO feed_cache (
                    cache_key, feed_name, request_url, etag, last_modified,
                    body, content_sha256, fetched_at, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    feed_name = excluded.feed_name,
                    request_url = excluded.request_url,
                    etag = excluded.etag,
                    last_modified = excluded.last_modified,
                    body = excluded.body,
                    content_sha256 = excluded.content_sha256,
                    fetched_at = excluded.fetched_at,
                    checked_at = excluded.checked_at
                """,
                (
                    key,
                    str(feed_name),
                    str(url),
                    etag,
                    last_modified,
                    sqlite3.Binary(body),
                    hashlib.sha256(body).hexdigest(),
                    now,
                    now,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    # Do not swallow HTTP errors: the source collector decides whether a
    # transient 5xx merits its existing single retry. A 429 is not retried.
    try:
        response.from_cache = False
        response.not_modified = False
    except Exception:
        pass
    return response


def canonicalize_url(value: Any) -> str:
    """Canonical key for deduplication; the original URL is never overwritten."""
    raw_url = str(value or "").strip()
    if not raw_url:
        return ""
    try:
        parts = urlsplit(raw_url)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or not parts.hostname:
            return ""
        if parts.username is not None or parts.password is not None:
            return ""

        hostname = parts.hostname.lower()
        port = parts.port
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        netloc = hostname
        if port and not (
            (scheme == "http" and port == 80)
            or (scheme == "https" and port == 443)
        ):
            netloc = f"{netloc}:{port}"

        tracking_keys = {
            "fbclid", "gclid", "dclid", "mc_cid", "mc_eid",
            "igshid", "ocid", "cmpid",
        }
        query = [
            (key, item)
            for key, item in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_")
            and key.lower() not in tracking_keys
        ]
        path = parts.path.rstrip("/") or "/"
        return urlunsplit((scheme, netloc, path, urlencode(query, doseq=True), ""))
    except (TypeError, ValueError):
        return ""


def deduplicate_articles(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge identical article URLs while preserving all source provenance."""
    merged: list[dict[str, Any]] = []
    position_by_url: dict[str, int] = {}

    for original in items or []:
        item = dict(original)
        url = str(item.get("link") or item.get("url") or "").strip()
        key = canonicalize_url(url)
        if not key:
            if url:
                merged.append(item)
            continue

        if key not in position_by_url:
            source = str(item.get("source") or "").strip()
            item["source_names"] = sorted({source} if source else set())
            item["providers"] = sorted({
                str(item.get("provider") or "").strip()
            } - {""})
            position_by_url[key] = len(merged)
            merged.append(item)
            continue

        existing = merged[position_by_url[key]]
        sources = set(existing.get("source_names", []) or [])
        providers = set(existing.get("providers", []) or [])
        if existing.get("source"):
            sources.add(str(existing["source"]).strip())
        if item.get("source"):
            sources.add(str(item["source"]).strip())
        if item.get("provider"):
            providers.add(str(item["provider"]).strip())
        sources.discard("")
        providers.discard("")
        existing["source_names"] = sorted(sources)
        existing["providers"] = sorted(providers)
        for field in (
            "description", "summary", "published", "title",
            "entities", "company_names", "security_codes",
        ):
            if not existing.get(field) and item.get(field):
                existing[field] = item[field]

    return merged


def cache_stats(cache_path: str | os.PathLike[str] | None = None) -> dict[str, int]:
    """Small diagnostic count; no cached article content is returned."""
    connection = _connect(cache_path)
    try:
        row = connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(length(body)), 0) FROM feed_cache"
        ).fetchone()
        return {"feeds": int(row[0]), "body_bytes": int(row[1])}
    finally:
        connection.close()
