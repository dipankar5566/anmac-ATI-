"""The single-user access gate is the bot's only line of defense - anyone who finds the
bot can message it, and only the one authorized Telegram user ID may ever reach a handler
(which spends API budget and exposes lead data). These lock that gate down."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from ati.telegram_bot.auth import require_authorized

_AUTHORIZED = 12345


def _update_from(user_id: int | None) -> MagicMock:
    update = MagicMock()
    if user_id is None:
        update.effective_user = None
    else:
        update.effective_user.id = user_id
    return update


async def test_authorized_user_reaches_the_handler():
    handler = AsyncMock(return_value="ran")
    wrapped = require_authorized(_AUTHORIZED)(handler)
    result = await wrapped(_update_from(_AUTHORIZED), MagicMock())
    assert result == "ran"
    handler.assert_awaited_once()


async def test_unauthorized_user_is_silently_blocked():
    handler = AsyncMock()
    wrapped = require_authorized(_AUTHORIZED)(handler)
    result = await wrapped(_update_from(999), MagicMock())
    assert result is None
    handler.assert_not_awaited()


async def test_unconfigured_gate_blocks_everyone():
    # No authorized ID set yet (fresh install) => the bot answers no one, rather than
    # defaulting to open.
    handler = AsyncMock()
    wrapped = require_authorized(None)(handler)
    assert await wrapped(_update_from(_AUTHORIZED), MagicMock()) is None
    handler.assert_not_awaited()


async def test_update_without_a_user_is_blocked():
    # e.g. a channel/anonymous update with no effective_user - must not fall through.
    handler = AsyncMock()
    wrapped = require_authorized(_AUTHORIZED)(handler)
    assert await wrapped(_update_from(None), MagicMock()) is None
    handler.assert_not_awaited()
