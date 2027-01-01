"""Quota ledger, response cache, and run-level circuit breaker for optional APIs.

This module is intentionally provider-agnostic and uses SQLite from the standard
library. It does not make network requests or store credentials. Callers must
reserve quota before a request and record the provider's actual charged amount
when a trustworthy response header is available.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
PROVIDERS = {"dalalos", "fincrux"}
BREAKER_HTTP_STATUSES = {401, 402, 403, 429}


class QuotaExceeded(RuntimeError):
    pass


class CircuitOpen(RuntimeError):
    pass


class ProviderQuotaLedger:
    """Persistent local quota accounting and cache for optional data providers."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        dalalos_monthly_cap: int = 500,
        fincrux_daily_cap: int = 5,
        dalalos_routine_target: int = 300,
        fincrux_routine_target: int = 3,
    ) -> None:
        self.db_path = str(db_path)
        self.caps = {"dalalos": int(dalalos_monthly_cap), "fincrux": int(fincrux_daily_cap)}
        self.targets = {
            "dalalos": min(int(dalalos_routine_target), self.caps["dalalos"]),
            "fincrux": min(int(fincrux_routine_target), self.caps["fincrux"]),
        }
        if any(value < 0 for value in self.caps.values()) or any(value < 0 for value in self.targets.values()):
            raise ValueError("quota caps must be non-negative")
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _connection(self):
        """Commit or roll back a transaction and always release the DB handle."""
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self._connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS provider_usage (
                    provider TEXT NOT NULL,
                    window_key TEXT NOT NULL,
                    units INTEGER NOT NULL CHECK(units >= 0),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(provider, window_key)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS provider_breakers (
                    provider TEXT NOT NULL,
                    window_key TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    opened_at TEXT NOT NULL,
                    PRIMARY KEY(provider, window_key)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS provider_cache (
                    cache_key TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)

    @staticmethod
    def _provider(provider: str) -> str:
        value = str(provider).strip().lower()
        if value not in PROVIDERS:
            raise ValueError(f"unsupported provider: {provider}")
        return value

    @staticmethod
    def _now(now: datetime | None = None) -> datetime:
        if now is None:
            return datetime.now(IST)
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        return now.astimezone(IST)

    @classmethod
    def _window(cls, provider: str, now: datetime | None = None) -> str:
        local = cls._now(now)
        return local.strftime("%Y-%m" if provider == "dalalos" else "%Y-%m-%d")

    def usage(self, provider: str, *, now: datetime | None = None) -> dict[str, int | str]:
        provider = self._provider(provider)
        window = self._window(provider, now)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT units FROM provider_usage WHERE provider=? AND window_key=?",
                (provider, window),
            ).fetchone()
        used = int(row["units"]) if row else 0
        return {"provider": provider, "window": window, "used": used,
                "cap": self.caps[provider], "remaining": max(0, self.caps[provider] - used)}

    def is_open(self, provider: str, *, now: datetime | None = None) -> bool:
        provider = self._provider(provider)
        window = self._window(provider, now)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM provider_breakers WHERE provider=? AND window_key=?",
                (provider, window),
            ).fetchone()
        return row is not None

    def reserve(
        self, provider: str, units: int = 1, *, priority: bool = False,
        now: datetime | None = None,
    ) -> str:
        """Reserve quota atomically; priority=True may use the protected reserve."""
        provider = self._provider(provider)
        if isinstance(units, bool) or int(units) != units or units <= 0:
            raise ValueError("units must be a positive integer")
        window = self._window(provider, now)
        timestamp = self._now(now).isoformat()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            breaker = conn.execute(
                "SELECT reason FROM provider_breakers WHERE provider=? AND window_key=?",
                (provider, window),
            ).fetchone()
            if breaker:
                raise CircuitOpen(f"{provider} circuit open: {breaker['reason']}")
            row = conn.execute(
                "SELECT units FROM provider_usage WHERE provider=? AND window_key=?",
                (provider, window),
            ).fetchone()
            used = int(row["units"]) if row else 0
            limit = self.caps[provider] if priority else self.targets[provider]
            if used + int(units) > limit:
                label = "hard quota" if priority else "routine target"
                raise QuotaExceeded(f"{provider} {label} exhausted for {window}")
            conn.execute(
                """INSERT INTO provider_usage(provider,window_key,units,updated_at)
                   VALUES(?,?,?,?) ON CONFLICT(provider,window_key)
                   DO UPDATE SET units=excluded.units, updated_at=excluded.updated_at""",
                (provider, window, used + int(units), timestamp),
            )
        return window

    def reconcile_charge(
        self, provider: str, window: str, reserved_units: int, actual_units: int
    ) -> None:
        """Adjust a reservation to a provider-reported charge; never allow negative usage."""
        provider = self._provider(provider)
        if reserved_units < 0 or actual_units < 0:
            raise ValueError("charges cannot be negative")
        delta = int(actual_units) - int(reserved_units)
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT units FROM provider_usage WHERE provider=? AND window_key=?",
                (provider, window),
            ).fetchone()
            if row is None or int(row["units"]) < reserved_units:
                raise ValueError("reservation does not exist")
            updated = int(row["units"]) + delta
            if updated < 0:
                raise ValueError("charge reconciliation would make usage negative")
            conn.execute(
                "UPDATE provider_usage SET units=?, updated_at=? WHERE provider=? AND window_key=?",
                (updated, datetime.now(IST).isoformat(), provider, window),
            )
            if updated > self.caps[provider]:
                conn.execute(
                    """INSERT OR REPLACE INTO provider_breakers
                       (provider,window_key,reason,opened_at) VALUES(?,?,?,?)""",
                    (provider, window, "provider-reported charge exceeded local cap",
                     datetime.now(IST).isoformat()),
                )

    def record_http_outcome(
        self, provider: str, status_code: int, *, now: datetime | None = None
    ) -> bool:
        """Open the provider circuit on auth, plan/credit, or rate-limit responses."""
        provider = self._provider(provider)
        if int(status_code) not in BREAKER_HTTP_STATUSES:
            return False
        window = self._window(provider, now)
        reason = f"HTTP_{int(status_code)}_NO_RETRY"
        with self._connection() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO provider_breakers
                   (provider,window_key,reason,opened_at) VALUES(?,?,?,?)""",
                (provider, window, reason, self._now(now).isoformat()),
            )
        return True

    @staticmethod
    def cache_key(provider: str, endpoint: str, params: dict[str, Any]) -> str:
        """Hash a canonical request identity; callers must omit all credentials."""
        provider_value = ProviderQuotaLedger._provider(provider)
        clean = {"provider": provider_value, "endpoint": str(endpoint),
                 "params": params}
        encoded = json.dumps(clean, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def cache_get(self, cache_key: str, *, now: datetime | None = None) -> Any | None:
        local = self._now(now)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT expires_at,payload_json FROM provider_cache WHERE cache_key=?",
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        expires = datetime.fromisoformat(row["expires_at"])
        if expires <= local:
            with self._connection() as conn:
                conn.execute("DELETE FROM provider_cache WHERE cache_key=?", (cache_key,))
            return None
        return json.loads(row["payload_json"])

    def cache_set(
        self, cache_key: str, provider: str, payload: Any, ttl_seconds: int,
        *, now: datetime | None = None,
    ) -> None:
        provider = self._provider(provider)
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        local = self._now(now)
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        with self._connection() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO provider_cache
                   (cache_key,provider,expires_at,payload_json,created_at)
                   VALUES(?,?,?,?,?)""",
                (cache_key, provider, (local.timestamp() + ttl_seconds),
                 encoded, local.isoformat()),
            )
            # Store UTC/offset-aware ISO consistently for comparisons.
            conn.execute(
                "UPDATE provider_cache SET expires_at=? WHERE cache_key=?",
                (datetime.fromtimestamp(local.timestamp() + ttl_seconds, IST).isoformat(),
                 cache_key),
            )

