"""Thread-safe SQLite access layer.

SQLite connections cannot be shared across threads, and this app has (at least) two
threads that touch the database concurrently once the Telegram bot is enabled: the Qt
main/worker threads and the bot's own asyncio-loop thread. DatabaseManager hands out one
connection per thread (thread-local storage) with WAL journal mode enabled, which allows
concurrent readers alongside a single writer without callers needing to coordinate locking.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from ati.config.secrets import get_app_data_dir


def default_db_path() -> Path:
    return get_app_data_dir() / "ati.db"


def default_schema_path() -> Path:
    # data/schema.sql lives at the project root, two levels above this file (ati/core/db.py).
    return Path(__file__).resolve().parents[2] / "data" / "schema.sql"


class DatabaseManager:
    """Owns the SQLite file, applies the schema once, and hands out thread-local connections."""

    def __init__(self, db_path: Path | None = None, schema_path: Path | None = None) -> None:
        self._db_path = db_path or default_db_path()
        self._schema_path = schema_path or default_schema_path()
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self._schema_applied = False
        self._ensure_schema()

    def _raw_connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        # WAL permits one writer at a time. Both the GUI worker thread and the Telegram
        # bot's own thread can trigger a search (and its writes) at once, so without a busy
        # timeout the second writer would get an immediate "database is locked" error
        # instead of briefly waiting its turn. 5s is far longer than any single write here.
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._init_lock:
            if self._schema_applied:
                return
            conn = self._raw_connect()
            try:
                conn.executescript(self._schema_path.read_text(encoding="utf-8"))
                self._apply_migrations(conn)
            finally:
                conn.close()
            self._schema_applied = True

    @staticmethod
    def _apply_migrations(conn: sqlite3.Connection) -> None:
        """Additive, idempotent column migrations for databases created before a column
        existed. `CREATE TABLE IF NOT EXISTS` in schema.sql never alters an already-created
        table, so a user's existing ati.db (with real leads in it) would otherwise be
        missing columns added in later versions. Each migration is guarded by a
        PRAGMA table_info check so re-running is a no-op."""
        migrations: list[tuple[str, str, str]] = [
            # (table, column, ALTER statement) - add newly-introduced columns in place.
            ("contacts", "whatsapp", "ALTER TABLE contacts ADD COLUMN whatsapp TEXT"),
        ]
        for table, column, alter_sql in migrations:
            # PRAGMA table_info columns are (cid, name, type, ...); index by position so
            # this works regardless of whether the connection has a Row factory set.
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if column not in existing:
                conn.execute(alter_sql)

    @property
    def connection(self) -> sqlite3.Connection:
        """This thread's dedicated connection, created lazily on first use."""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._raw_connect()
            self._local.conn = conn
        return conn

    def close_thread_connection(self) -> None:
        """Close (only) the calling thread's connection. Call when a worker thread exits."""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        return self.connection.execute(sql, params)

    def executemany(self, sql: str, seq_of_params) -> sqlite3.Cursor:
        return self.connection.executemany(sql, seq_of_params)

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        return self.connection.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        return self.connection.execute(sql, params).fetchone()

    def transaction(self) -> "_Transaction":
        """Context manager for a multi-statement atomic transaction on this thread's connection.

        Usage:
            with db.transaction() as conn:
                conn.execute(...)
                conn.execute(...)
        """
        return _Transaction(self.connection)


class _Transaction:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def __enter__(self) -> sqlite3.Connection:
        self._conn.execute("BEGIN")
        return self._conn

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            self._conn.execute("COMMIT")
        else:
            self._conn.execute("ROLLBACK")
        return False
