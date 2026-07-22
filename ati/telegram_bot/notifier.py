"""Sends proactive Telegram alerts for high-scoring leads and search-completion messages.
Called from ati.telegram_bot.bot.TelegramBotService, which schedules these coroutines onto
the bot's own event loop via asyncio.run_coroutine_threadsafe - safe to trigger from any
thread, so a GUI-triggered search's high-score leads reach Telegram exactly like a
Telegram-triggered search's would.
"""

from __future__ import annotations

import logging

from telegram import Bot
from telegram.constants import ParseMode

from ati.core.models import Company

logger = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(self, bot: Bot, chat_id: int) -> None:
        self._bot = bot
        self._chat_id = chat_id

    async def notify_company(self, company: Company) -> None:
        try:
            await self._bot.send_message(
                chat_id=self._chat_id,
                text=self._format_alert(company),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception:
            logger.exception("Failed to send Telegram alert for company %r", company.name)

    async def notify_search_finished(self, search_id: int, result_count: int, status: str) -> None:
        try:
            await self._bot.send_message(
                chat_id=self._chat_id,
                text=f"Search #{search_id} {status} - {result_count} leads found.",
            )
        except Exception:
            logger.exception("Failed to send Telegram search-finished notification")

    @staticmethod
    def _format_alert(company: Company) -> str:
        best = company.best_contact
        contact_line = f"{best.name or 'Unnamed'} - {best.title}" if best else "No named contact found"
        summary = company.ai_summary_data.short_summary if company.ai_summary_data else ""
        return (
            f"<b>High-score lead: {company.name}</b>\n"
            f"Score: {company.lead_score:.0f}/100\n"
            f"Location: {company.country or 'unknown'}\n"
            f"Contact: {contact_line}\n"
            f"Website: {company.website_url or 'unknown'}\n"
            f"{summary}"
        )
