"""Telegram command/conversation handlers, with the telegram Update/context mocked (no
network, no real bot). Covers the empty-state replies, the /search conversation's product
step (fixed and custom paths), the confirm gate, and query-input construction - the logic
most likely to break silently since there's no compiler check on the telegram plumbing."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from telegram.ext import ConversationHandler

from ati.config.constants import CUSTOM_PRODUCT_LABEL
from ati.core.db import DatabaseManager
from ati.orchestration.hooks import PipelineHooks
from ati.telegram_bot.handlers import GEOGRAPHY, PRODUCT, TelegramHandlers


def _handlers(db: DatabaseManager) -> TelegramHandlers:
    return TelegramHandlers(db, PipelineHooks())


def _update(text: str = "") -> MagicMock:
    update = MagicMock()
    update.message.text = text
    update.message.reply_text = AsyncMock()
    update.message.reply_document = AsyncMock()
    return update


def _context(user_data: dict | None = None) -> MagicMock:
    ctx = MagicMock()
    ctx.user_data = user_data if user_data is not None else {}
    return ctx


def _last_reply(update: MagicMock) -> str:
    return update.message.reply_text.call_args[0][0]


async def test_cmd_help_lists_the_commands(db: DatabaseManager):
    update = _update()
    await _handlers(db).cmd_help(update, _context())
    text = _last_reply(update)
    assert "/search" in text and "/leads" in text and "/status" in text


async def test_cmd_status_reports_no_searches_on_empty_db(db: DatabaseManager):
    update = _update()
    await _handlers(db).cmd_status(update, _context())
    assert "No searches" in _last_reply(update)


async def test_cmd_leads_replies_and_sends_no_file_when_empty(db: DatabaseManager):
    update = _update()
    await _handlers(db).cmd_leads(update, _context())
    assert "No searches" in _last_reply(update)
    update.message.reply_document.assert_not_awaited()


async def test_search_product_fixed_moves_to_geography(db: DatabaseManager):
    ctx = _context()
    state = await _handlers(db).cmd_search_product(_update("Millets"), ctx)
    assert state == GEOGRAPHY
    assert ctx.user_data["product"] == "Millets"
    assert ctx.user_data["custom_product"] is None


async def test_search_product_custom_flow_two_steps(db: DatabaseManager):
    handlers = _handlers(db)
    ctx = _context()
    # Step 1: pick "Custom..." -> stay on PRODUCT, awaiting the typed name.
    assert await handlers.cmd_search_product(_update(CUSTOM_PRODUCT_LABEL), ctx) == PRODUCT
    assert ctx.user_data.get("awaiting_custom_product") is True
    # Step 2: type the custom product -> advance to GEOGRAPHY.
    assert await handlers.cmd_search_product(_update("Turmeric Powder"), ctx) == GEOGRAPHY
    assert ctx.user_data["custom_product"] == "Turmeric Powder"
    assert ctx.user_data["product"] is None


async def test_search_confirm_rejects_anything_but_yes(db: DatabaseManager):
    update = _update("no")
    ctx = _context({"_pipeline": MagicMock(), "_query_input": MagicMock()})
    state = await _handlers(db).cmd_search_confirm(update, ctx)
    assert state == ConversationHandler.END
    assert "Cancelled" in _last_reply(update)
    assert ctx.user_data == {}  # conversation state cleared


def test_build_query_input_maps_context_and_tags_source(db: DatabaseManager):
    ctx = _context({"product": "Rice", "custom_product": None, "country": "Germany", "worldwide": False})
    qi = _handlers(db)._build_query_input(ctx)
    assert qi.product == "Rice"
    assert qi.country == "Germany"
    assert qi.worldwide is False
    assert qi.created_by == "telegram"
