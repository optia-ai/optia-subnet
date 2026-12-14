"""SQLite result cache plus the spend ledger, in one file.

cache:  key = sha256 of [kind, name, model version, text(s)] -> JSON value. Same text, same answer for every validator.
spend:  (period, bucket) -> USD spent and call count. Buckets: "daily" (period = UTC day, PROXY_CAP_USD),
        "weekly" (period = ISO week in UTC, PROXY_WEEKLY_CAP_USD) and "binoculars" (UTC day, call count only).
Charges are reserved before a paid call and refunded if the call fails, so concurrent requests never pass a cap.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import threading
import time


def cache_key(kind: str, name: str, version: str, *texts: str) -> str:
    """Unambiguous key: the parts are JSON-encoded before hashing, so no separator can collide."""
    return hashlib.sha256(json.dumps([kind, name, version, *texts], ensure_ascii=False).encode()).hexdigest()


def utc_day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def iso_week(now: float) -> str:
    y, w, _ = dt.datetime.fromtimestamp(now, dt.timezone.utc).isocalendar()
    return f"{y}-W{w:02d}"


def period_for(bucket: str, now: float) -> str:
    return iso_week(now) if bucket == "weekly" else utc_day(now)


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            d = os.path.dirname(os.path.abspath(path))
            os.makedirs(d, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self._lock = threading.Lock()
        with self._lock:
            if path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT NOT NULL, created REAL NOT NULL)")
            self._db.execute("CREATE TABLE IF NOT EXISTS spend (period TEXT NOT NULL, bucket TEXT NOT NULL, usd REAL NOT NULL DEFAULT 0,"
                             " calls INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (period, bucket))")

    # ---- cache ----
    def get(self, key: str):
        with self._lock:
            row = self._db.execute("SELECT value FROM cache WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key: str, value) -> None:
        with self._lock:   # first write wins: a result, once cached, never changes
            self._db.execute("INSERT OR IGNORE INTO cache (key, value, created) VALUES (?, ?, ?)", (key, json.dumps(value), time.time()))

    # ---- ledger ----
    def spent(self, bucket: str, now: float) -> float:
        with self._lock:
            row = self._db.execute("SELECT usd FROM spend WHERE period = ? AND bucket = ?", (period_for(bucket, now), bucket)).fetchone()
        return float(row[0]) if row else 0.0

    def calls(self, bucket: str, now: float) -> int:
        with self._lock:
            row = self._db.execute("SELECT calls FROM spend WHERE period = ? AND bucket = ?", (period_for(bucket, now), bucket)).fetchone()
        return int(row[0]) if row else 0

    def try_charge(self, bucket: str, usd: float, cap: float, now: float) -> bool:
        """Reserve `usd` in the bucket's current period if that keeps it at or under `cap`. Atomic."""
        period = period_for(bucket, now)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute("SELECT usd FROM spend WHERE period = ? AND bucket = ?", (period, bucket)).fetchone()
                cur = float(row[0]) if row else 0.0
                if cur + usd > cap + 1e-9:
                    self._db.execute("ROLLBACK")
                    return False
                self._db.execute("INSERT INTO spend (period, bucket, usd, calls) VALUES (?, ?, ?, 1) ON CONFLICT (period, bucket)"
                                 " DO UPDATE SET usd = usd + excluded.usd, calls = calls + 1", (period, bucket, usd))
                self._db.execute("COMMIT")
                return True
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def refund(self, bucket: str, usd: float, now: float) -> None:
        with self._lock:
            self._db.execute("UPDATE spend SET usd = MAX(0, usd - ?), calls = MAX(0, calls - 1) WHERE period = ? AND bucket = ?",
                             (usd, period_for(bucket, now), bucket))

    def try_count(self, bucket: str, limit: int, now: float) -> bool:
        """Count one call in the bucket's UTC day if that keeps it at or under `limit`. Atomic."""
        period = period_for(bucket, now)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute("SELECT calls FROM spend WHERE period = ? AND bucket = ?", (period, bucket)).fetchone()
            if (int(row[0]) if row else 0) + 1 > limit:
                self._db.execute("ROLLBACK")
                return False
            self._db.execute("INSERT INTO spend (period, bucket, usd, calls) VALUES (?, ?, 0, 1) ON CONFLICT (period, bucket)"
                             " DO UPDATE SET calls = calls + 1", (period, bucket))
            self._db.execute("COMMIT")
            return True

    def uncount(self, bucket: str, now: float) -> None:
        self.refund(bucket, 0.0, now)

    def close(self) -> None:
        with self._lock:
            self._db.close()
