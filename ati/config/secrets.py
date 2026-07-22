"""Secure storage for API keys and the Telegram bot token.

Primary backend is the OS-native credential store via the `keyring` package
(Windows Credential Locker on Windows, Keychain on macOS, Secret Service on Linux).
If no OS keyring backend is available, secrets fall back to a locally encrypted
file (Fernet, key derived from a machine-specific value) so the app still works,
with `using_fallback()` exposed so the Settings UI can show a visible warning.

Nothing handled by this module is ever written to the SQLite `settings` table or
any plaintext config file.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import uuid
from pathlib import Path

import keyring
import keyring.errors
from cryptography.fernet import Fernet, InvalidToken

from ati.config.constants import APP_NAME

logger = logging.getLogger(__name__)

# Fixed application-level salt (not secret by itself - it only adds domain separation
# for the machine-derived fallback key, it is not the source of confidentiality).
_FALLBACK_SALT = b"ati-anmac-trade-intelligence-v1"

_SECRET_NAMES = (
    "openai_api_key",
    "tavily_api_key",
    "google_places_api_key",
    "telegram_bot_token",
)


def get_app_data_dir() -> Path:
    """Return the per-user application data directory, creating it if needed.

    Windows: %APPDATA%\\ATI
    macOS:   ~/Library/Application Support/ATI
    Linux:   ~/.local/share/ATI
    """
    import os
    import sys

    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    app_dir = base / APP_NAME
    app_dir.mkdir(parents=True, exist_ok=True)
    return app_dir


def _fallback_key() -> bytes:
    """Derive a deterministic Fernet key from a machine-specific identifier.

    This is a best-effort fallback for environments without an OS keyring backend,
    not a substitute for real OS-level credential protection.
    """
    machine_id = str(uuid.getnode()).encode("utf-8")
    digest = hashlib.pbkdf2_hmac("sha256", machine_id, _FALLBACK_SALT, iterations=200_000)
    return base64.urlsafe_b64encode(digest)


def _fallback_path() -> Path:
    return get_app_data_dir() / "secrets.enc"


def _keyring_usable() -> bool:
    """Probe whether a real OS keyring backend is available (vs. keyring's fail-closed stub)."""
    try:
        backend = keyring.get_keyring()
        # keyring falls back to `keyring.backends.fail.Keyring` when nothing usable is found.
        return backend.__class__.__module__ != "keyring.backends.fail"
    except Exception:  # pragma: no cover - defensive, keyring backend probing is best-effort
        return False


_USING_FALLBACK = not _keyring_usable()


def using_fallback() -> bool:
    """True if secrets are stored in the local encrypted file instead of the OS keyring."""
    return _USING_FALLBACK


def _load_fallback_store() -> dict[str, str]:
    import json

    path = _fallback_path()
    if not path.exists():
        return {}
    try:
        fernet = Fernet(_fallback_key())
        decrypted = fernet.decrypt(path.read_bytes())
        return json.loads(decrypted.decode("utf-8"))
    except (InvalidToken, ValueError, OSError) as exc:
        logger.error("Failed to read fallback secrets store, treating as empty: %s", exc)
        return {}


def _save_fallback_store(store: dict[str, str]) -> None:
    import json

    fernet = Fernet(_fallback_key())
    payload = json.dumps(store).encode("utf-8")
    _fallback_path().write_bytes(fernet.encrypt(payload))


def get_secret(name: str) -> str | None:
    """Retrieve a stored secret by name (e.g. 'openai_api_key'), or None if unset."""
    if _USING_FALLBACK:
        return _load_fallback_store().get(name)
    try:
        return keyring.get_password(APP_NAME, name)
    except keyring.errors.KeyringError as exc:
        logger.error("Keyring read failed for %s: %s", name, exc)
        return None


def set_secret(name: str, value: str) -> None:
    """Store a secret by name. Overwrites any existing value."""
    if _USING_FALLBACK:
        store = _load_fallback_store()
        store[name] = value
        _save_fallback_store(store)
        return
    try:
        keyring.set_password(APP_NAME, name, value)
    except keyring.errors.KeyringError as exc:
        logger.error("Keyring write failed for %s: %s", name, exc)
        raise


def delete_secret(name: str) -> None:
    """Remove a stored secret by name. No-op if it was never set."""
    if _USING_FALLBACK:
        store = _load_fallback_store()
        store.pop(name, None)
        _save_fallback_store(store)
        return
    try:
        keyring.delete_password(APP_NAME, name)
    except keyring.errors.PasswordDeleteError:
        pass  # already absent
    except keyring.errors.KeyringError as exc:
        logger.error("Keyring delete failed for %s: %s", name, exc)


def known_secret_names() -> tuple[str, ...]:
    """Names of every secret slot the app knows how to store (for the Settings UI)."""
    return _SECRET_NAMES
