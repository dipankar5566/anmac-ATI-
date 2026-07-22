"""DatabaseManager reliability: the busy_timeout that lets the GUI and Telegram threads
write concurrently without a 'database is locked' error, and a concurrent-writer smoke test
that exercises it."""

from __future__ import annotations

import threading

from ati.core.db import DatabaseManager


def test_connection_sets_busy_timeout(db: DatabaseManager):
    # 5000ms, so a second writer waits its turn instead of erroring immediately.
    assert db.connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_concurrent_writers_do_not_deadlock_or_error(db: DatabaseManager):
    # Two threads writing at once is exactly the GUI-worker + Telegram-bot scenario. With
    # busy_timeout set they serialize cleanly; without it this would raise OperationalError
    # ("database is locked") under contention.
    errors: list[Exception] = []
    rows_per_thread = 40

    def writer(tag: str) -> None:
        try:
            for i in range(rows_per_thread):
                db.execute(
                    "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (f"{tag}_{i}", "v", "now"),
                )
        except Exception as exc:  # noqa: BLE001 - we assert on collected errors below
            errors.append(exc)
        finally:
            db.close_thread_connection()

    threads = [threading.Thread(target=writer, args=(f"t{n}",)) for n in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    count = db.query_one("SELECT COUNT(*) AS c FROM settings")["c"]
    assert count >= 2 * rows_per_thread
