"""Entry point for Anmac Trade Intelligence (ATI).

Boot order: logging -> database -> .env import (if present) -> shared pipeline hooks ->
optional Telegram companion bot -> PySide6 GUI -> extension discovery. Everything the GUI
depends on already exists by the time MainWindow is constructed; extension discovery runs
last since Phase 1 ships no real extensions and it's a pure addition on top of an
already-working app.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from ati.config.constants import APP_DISPLAY_NAME
from ati.config.env_loader import seed_from_env_file
from ati.core.db import DatabaseManager
from ati.extensions.base import AppContext
from ati.extensions.registry import ExtensionRegistry
from ati.gui.app import MainWindow
from ati.orchestration.factory import build_pipeline
from ati.orchestration.hooks import PipelineHooks
from ati.telegram_bot.bot import TelegramBotService
from ati.utils.logging_setup import configure_logging

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent


def main() -> int:
    configure_logging()
    logger.info("Starting %s", APP_DISPLAY_NAME)

    db = DatabaseManager()
    seed_from_env_file(db, PROJECT_ROOT)
    hooks = PipelineHooks()

    telegram_service = TelegramBotService(db, hooks)
    telegram_service.start()

    app = QApplication(sys.argv)
    app.setApplicationName(APP_DISPLAY_NAME)
    app.setQuitOnLastWindowClosed(True)

    window = MainWindow(db, app, hooks)

    extension_context = AppContext(
        db=db,
        settings=window.settings,
        pipeline_factory=lambda: build_pipeline(db, hooks),
        register_sidebar_page=window.add_extension_page,
        register_pipeline_hook=hooks.add_hook,
    )
    ExtensionRegistry().discover_and_register(extension_context)

    window.show()
    exit_code = app.exec()

    telegram_service.stop()
    db.close_thread_connection()
    logger.info("%s exited with code %s", APP_DISPLAY_NAME, exit_code)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
