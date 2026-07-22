"""Optional convenience for editor-based setup: if a `.env` file exists in the project
root, its values seed the secure secrets store (API keys) and the relevant AppSettings
fields (Telegram config) once at startup.

Keys are moved into the OS keyring / encrypted secrets store immediately (see
ati.config.secrets) - the app never reads raw key values from `.env` anywhere else, so
this is purely a one-time import convenience, not a second place secrets live. `.env` is
listed in `.gitignore` so it's never committed even if you leave it in place.
"""

from __future__ import annotations

import logging
from pathlib import Path

from ati.config import secrets as secrets_module
from ati.config.settings import AppSettings
from ati.core.db import DatabaseManager
from ati.core.repository import SettingsRepository

logger = logging.getLogger(__name__)

# Maps a .env variable name to the secret slot it fills (see secrets.known_secret_names()).
_SECRET_ENV_KEYS: dict[str, str] = {
    "OPENAI_API_KEY": "openai_api_key",
    "TAVILY_API_KEY": "tavily_api_key",
    "GOOGLE_PLACES_API_KEY": "google_places_api_key",
    "TELEGRAM_BOT_TOKEN": "telegram_bot_token",
}


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def seed_from_env_file(db: DatabaseManager, project_root: Path) -> None:
    """No-op if no `.env` file exists. Safe to call on every startup - re-importing the
    same values is idempotent."""
    env_path = project_root / ".env"
    if not env_path.exists():
        return

    values = _parse_env_file(env_path)
    if not values:
        return

    imported = []
    for env_key, secret_name in _SECRET_ENV_KEYS.items():
        if values.get(env_key):
            secrets_module.set_secret(secret_name, values[env_key])
            imported.append(env_key)

    settings_repo = SettingsRepository(db)
    settings = AppSettings.load(settings_repo)
    settings_changed = False

    raw_user_id = values.get("TELEGRAM_AUTHORIZED_USER_ID", "").strip()
    if raw_user_id:
        try:
            settings.telegram_authorized_user_id = int(raw_user_id)
            settings_changed = True
        except ValueError:
            logger.warning("TELEGRAM_AUTHORIZED_USER_ID in .env is not a valid number - ignoring it")

    if values.get("TELEGRAM_ENABLED", "").strip().lower() in ("1", "true", "yes"):
        settings.telegram_enabled = True
        settings_changed = True

    if settings_changed:
        settings.save(settings_repo)
        imported.append("Telegram settings")

    if imported:
        logger.info("Loaded from .env: %s", ", ".join(imported))
