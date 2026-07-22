"""TTL cache for OpenAI responses, keyed by a hash of (operation, normalized input or
content hash). Kept as its own small module (separate from ati.core.repository.CacheRepository,
which caches connector search responses) so AI-specific caching stays isolated even though
the table shape is similar.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from ati.core.db import DatabaseManager
from ati.core.models import utc_now_iso


def cache_key_for(operation: str, payload: dict) -> str:
    raw = json.dumps({"operation": operation, "payload": payload}, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AiCache:
    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def get(self, cache_key: str) -> dict | None:
        row = self._db.query_one(
            "SELECT response_json, expires_at FROM ai_cache WHERE cache_key = ?", (cache_key,)
        )
        if row is None or row["expires_at"] < utc_now_iso():
            return None
        return json.loads(row["response_json"])

    def set(
        self, cache_key: str, operation: str, response: dict, ttl_days: int, model_used: str | None = None
    ) -> None:
        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(days=ttl_days)).isoformat()
        self._db.execute(
            """INSERT INTO ai_cache (cache_key, operation, response_json, model_used, created_at, expires_at)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(cache_key) DO UPDATE SET
                 response_json = excluded.response_json, model_used = excluded.model_used,
                 created_at = excluded.created_at, expires_at = excluded.expires_at""",
            (cache_key, operation, json.dumps(response), model_used, now.isoformat(), expires_at),
        )
