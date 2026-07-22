"""User-editable application settings (everything except secrets - see ati.config.secrets).

AppSettings is persisted one field per row in the SQLite `settings` table via
ati.core.repository.SettingsRepository, so individual fields can be read/written
without re-serializing the whole object.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from ati.config.constants import (
    DEFAULT_DAILY_BUDGET_USD,
    DEFAULT_DEDUP_FUZZY_THRESHOLD,
    DEFAULT_MAX_RESULTS_PER_SEARCH,
    DEFAULT_OPENAI_MODEL,
    DEFAULT_TELEGRAM_ALERT_SCORE_THRESHOLD,
    DEFAULT_THEME,
)

if TYPE_CHECKING:
    from ati.core.repository import SettingsRepository


class AppSettings(BaseModel):
    """Snapshot of all user-configurable settings, mirrored 1:1 into the `settings` table."""

    theme: str = DEFAULT_THEME
    enabled_connectors: list[str] = Field(default_factory=lambda: ["tavily"])
    google_places_enabled: bool = False

    daily_budget_usd: float = DEFAULT_DAILY_BUDGET_USD
    max_results_per_search: int = DEFAULT_MAX_RESULTS_PER_SEARCH

    ai_model: str = DEFAULT_OPENAI_MODEL
    ai_decision_rank_enabled: bool = False

    dedup_fuzzy_threshold: int = DEFAULT_DEDUP_FUZZY_THRESHOLD

    telegram_enabled: bool = False
    telegram_authorized_user_id: int | None = None
    telegram_alert_score_threshold: float = DEFAULT_TELEGRAM_ALERT_SCORE_THRESHOLD

    @classmethod
    def load(cls, repo: "SettingsRepository") -> "AppSettings":
        """Build an AppSettings instance from whatever is currently persisted, filling
        in defaults for any field never saved before (e.g. on first launch)."""
        defaults = cls()
        values = {field: repo.get(field, default) for field, default in defaults.model_dump().items()}
        return cls.model_validate(values)

    def save(self, repo: "SettingsRepository") -> None:
        """Persist every field as its own row in the `settings` table."""
        for field, value in self.model_dump().items():
            repo.set(field, value)
