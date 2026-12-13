"""SQLite TTL local cache to eliminate rate limits and keep terminal switching instant."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class LocalCache:
    """Thread-safe SQLite key-value cache with reusable WAL connection and TTL pruning."""

    def __init__(self, db_path: Path | None = None) -> None:
        if db_path is None:
            cache_dir = Path.home() / ".cache" / "ashare-terminal"
            cache_dir.mkdir(parents=True, exist_ok=True)
            db_path = cache_dir / "cache.db"
        else:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._lock = threading.Lock()
        self._writes = 0
        self._conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kv_cache (
                    key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    ttl REAL NOT NULL
                )
                """
            )
            self._conn.commit()

    def get(self, key: str, allow_stale: bool = False) -> tuple[Any | None, bool]:
        """Return (value, is_stale). Returns (None, False) on cache miss."""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT payload, updated_at, ttl FROM kv_cache WHERE key = ?",
                (key,),
            ).fetchone()
        if not row:
            return None, False
        payload, updated_at, ttl = row
        is_stale = (now - updated_at) > ttl
        if is_stale and not allow_stale:
            return None, True
        try:
            return json.loads(payload), is_stale
        except json.JSONDecodeError:
            return None, False

    def set(self, key: str, value: Any, ttl: float) -> None:
        """Persist JSON-serializable payload with TTL in seconds."""
        now = time.time()
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO kv_cache (key, payload, updated_at, ttl)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    payload = excluded.payload,
                    updated_at = excluded.updated_at,
                    ttl = excluded.ttl
                """,
                (key, payload, now, ttl),
            )
            self._writes += 1
            # Prune entries stale for >7 days periodically to prevent unbounded DB growth
            if self._writes % 200 == 0:
                self._conn.execute(
                    "DELETE FROM kv_cache WHERE (updated_at + ttl) < ?",
                    (now - 7 * 86400.0,),
                )
            self._conn.commit()

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM kv_cache")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def __del__(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
