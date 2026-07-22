"""Telegram companion bot service lifecycle: starts on its own background thread (with its
own asyncio event loop) alongside the desktop app via main.py, and stops cleanly on app
exit. Only starts if AppSettings.telegram_enabled is set and both a bot token and an
authorized user ID are configured (Settings -> Telegram in the GUI).

High-score alerts work regardless of which front-end triggered the search: this service
registers notify_hook() on the shared PipelineHooks' HOOK_POST_SUMMARY point, so every
scored+summarized company from ANY SearchPipeline run (GUI or Telegram) passes through it.
notify_hook() is a plain synchronous method safe to call from any thread - it schedules the
actual Telegram send onto this bot's own event loop via asyncio.run_coroutine_threadsafe.
"""

from __future__ import annotations

import asyncio
import logging
import threading

from telegram.ext import ApplicationBuilder, CommandHandler, ConversationHandler, MessageHandler, filters

from ati.config.secrets import get_secret
from ati.config.settings import AppSettings
from ati.core.db import DatabaseManager
from ati.core.models import Company
from ati.core.repository import SettingsRepository
from ati.orchestration.hooks import HOOK_POST_SUMMARY, PipelineHooks
from ati.telegram_bot.auth import require_authorized
from ati.telegram_bot.handlers import CONFIRM, GEOGRAPHY, PRODUCT, TelegramHandlers
from ati.telegram_bot.notifier import TelegramNotifier

logger = logging.getLogger(__name__)


class TelegramBotService:
    def __init__(self, db: DatabaseManager, hooks: PipelineHooks) -> None:
        self._db = db
        self._hooks = hooks
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._application = None
        self._notifier: TelegramNotifier | None = None
        self._alert_threshold: float = 100.0

        # Self-registers so alerts flow for every search, GUI- or Telegram-triggered,
        # without main.py needing to know this service exists beyond calling start().
        self._hooks.add_hook(HOOK_POST_SUMMARY, self.notify_hook)

    def is_configured(self) -> bool:
        settings = AppSettings.load(SettingsRepository(self._db))
        token = get_secret("telegram_bot_token")
        return bool(settings.telegram_enabled and token and settings.telegram_authorized_user_id)

    def notify_hook(self, company: Company) -> None:
        """Sync callback safe to call from any thread. No-op until the bot's own event
        loop is actually running (a brief window right after start())."""
        if self._loop is None or self._notifier is None:
            return
        if company.lead_score < self._alert_threshold:
            return
        asyncio.run_coroutine_threadsafe(self._notifier.notify_company(company), self._loop)

    def start(self) -> None:
        if not self.is_configured():
            logger.info("Telegram bot not started: disabled, or missing token/authorized user ID")
            return
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="ati-telegram-bot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._loop is not None:
            asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop)
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception:
            logger.exception("Telegram bot thread crashed")
        finally:
            self._loop.close()
            self._loop = None

    async def _main(self) -> None:
        settings = AppSettings.load(SettingsRepository(self._db))
        token = get_secret("telegram_bot_token")
        authorized_user_id = settings.telegram_authorized_user_id
        self._alert_threshold = settings.telegram_alert_score_threshold

        self._application = ApplicationBuilder().token(token).build()
        app = self._application
        self._notifier = TelegramNotifier(app.bot, authorized_user_id)

        handlers = TelegramHandlers(self._db, self._hooks)
        gate = require_authorized(authorized_user_id)

        conv_handler = ConversationHandler(
            entry_points=[CommandHandler("search", gate(handlers.cmd_search_start))],
            states={
                PRODUCT: [MessageHandler(filters.TEXT & ~filters.COMMAND, gate(handlers.cmd_search_product))],
                GEOGRAPHY: [MessageHandler(filters.TEXT & ~filters.COMMAND, gate(handlers.cmd_search_geography))],
                CONFIRM: [MessageHandler(filters.TEXT & ~filters.COMMAND, gate(handlers.cmd_search_confirm))],
            },
            fallbacks=[CommandHandler("cancel", gate(handlers.cmd_search_cancel))],
        )
        app.add_handler(conv_handler)
        app.add_handler(CommandHandler("status", gate(handlers.cmd_status)))
        app.add_handler(CommandHandler("leads", gate(handlers.cmd_leads)))
        app.add_handler(CommandHandler("help", gate(handlers.cmd_help)))
        app.add_handler(CommandHandler("start", gate(handlers.cmd_help)))

        await app.initialize()
        await app.start()
        await app.updater.start_polling()
        logger.info("Telegram bot started and polling for updates")

        self._stop_event = asyncio.Event()
        await self._stop_event.wait()

    async def _shutdown(self) -> None:
        if self._application is not None:
            await self._application.updater.stop()
            await self._application.stop()
            await self._application.shutdown()
        if getattr(self, "_stop_event", None) is not None:
            self._stop_event.set()
