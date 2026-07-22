"""Shared pytest fixtures: an isolated, schema-applied SQLite database per test (a real
temp file rather than ':memory:', since DatabaseManager hands out one connection per
thread and SQLite's ':memory:' databases aren't shared across separate connections).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ati.core.db import DatabaseManager


@pytest.fixture
def db(tmp_path: Path) -> DatabaseManager:
    return DatabaseManager(db_path=tmp_path / "test_ati.db")
