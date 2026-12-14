"""SQLite TTL cache with provenance timestamps and stale-while-error fallback."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Tuple


class TTLCache:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS http_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    source TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def get(self, key: str, allow_stale: bool = False) -> Optional[Tuple[Any, dict]]:
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload, source, endpoint, fetched_at, expires_at FROM http_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        if not row:
            return None
        payload_str, source, endpoint, fetched_at, expires_at = row
        is_fresh = now <= expires_at
        if not is_fresh and not allow_stale:
            return None
        meta = {
            "source": source,
            "endpoint": endpoint,
            "fetched_at_utc": datetime.fromtimestamp(fetched_at, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "cached": True,
            "stale": not is_fresh,
            "age_seconds": round(max(0.0, now - fetched_at), 1),
        }
        return json.loads(payload_str), meta

    def set(self, key: str, payload: Any, source: str, endpoint: str, ttl_seconds: int) -> dict:
        now = time.time()
        expires_at = now + ttl_seconds
        serialized = json.dumps(payload, separators=(",", ":"))
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO http_cache (cache_key, payload, source, endpoint, fetched_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload = excluded.payload,
                    source = excluded.source,
                    endpoint = excluded.endpoint,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at
                """,
                (key, serialized, source, endpoint, now, expires_at),
            )
            conn.commit()
        return {
            "source": source,
            "endpoint": endpoint,
            "fetched_at_utc": datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "cached": False,
            "stale": False,
            "age_seconds": 0.0,
        }
