"""Single-user access gate: every incoming Telegram update is checked against the one
authorized numeric user ID configured in Settings -> Telegram. Anything else is silently
ignored and logged, so a stray or malicious message never burns API budget or exposes data.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from telegram import Update
from telegram.ext import ContextTypes

logger = logging.getLogger(__name__)

Handler = Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]


def require_authorized(authorized_user_id: int | None) -> Callable[[Handler], Handler]:
    """Decorator factory: wraps a handler so it only ever runs for the authorized user."""

    def decorator(handler: Handler) -> Handler:
        async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE):
            user_id = update.effective_user.id if update.effective_user else None
            if authorized_user_id is None or user_id != authorized_user_id:
                logger.warning("Ignored Telegram update from unauthorized user_id=%s", user_id)
                return None
            return await handler(update, context)

        return wrapped

    return decorator
