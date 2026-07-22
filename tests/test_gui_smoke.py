"""Headless GUI smoke test: construct the real MainWindow offscreen and switch through
every sidebar page. There's no compiler check on Qt page wiring, so this catches import
errors, broken page constructors, and layout/refresh crashes that would otherwise only
surface when the app is launched by hand. Rendered offscreen (QT_QPA_PLATFORM=offscreen)
so it runs in CI with no display."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ati.core.db import DatabaseManager  # noqa: E402 - must follow the offscreen env set above
from ati.orchestration.hooks import PipelineHooks  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_mainwindow_boots_and_every_page_switches(qapp, tmp_path: Path):
    from ati.gui.app import MainWindow, _PAGES

    # A throwaway DB (not the user's real ati.db) so the test is isolated.
    db = DatabaseManager(db_path=tmp_path / "gui_smoke.db")
    window = MainWindow(db, qapp, PipelineHooks())
    window.show()
    qapp.processEvents()

    assert window._stack.count() == len(_PAGES)

    for index in range(window._nav_list.count()):
        window._nav_list.setCurrentRow(index)
        qapp.processEvents()
        assert window._stack.currentIndex() == index

    window.close()
