"""Shared SearchPipeline construction: builds a fully-configured pipeline from the current
settings/secrets/budget. Reused by the GUI Search page, the Telegram bot's handlers, and
the extension AppContext's pipeline_factory, so there's exactly one place that knows how to
assemble a SearchPipeline instead of several copies that could drift apart.
"""

from __future__ import annotations

from ati.config.secrets import get_secret
from ati.config.settings import AppSettings
from ati.connectors.base import BudgetGuard
from ati.core.db import DatabaseManager
from ati.core.repository import ApiUsageRepository, SettingsRepository
from ati.orchestration.hooks import PipelineHooks
from ati.orchestration.search_pipeline import SearchPipeline


def build_pipeline(db: DatabaseManager, hooks: PipelineHooks) -> SearchPipeline:
    """Loads the latest settings/budget on every call, so a change made in Settings takes
    effect on the very next search without requiring an app restart."""
    settings = AppSettings.load(SettingsRepository(db))
    budget_guard = BudgetGuard(ApiUsageRepository(db), settings.daily_budget_usd)
    return SearchPipeline(
        db=db,
        settings=settings,
        openai_api_key=get_secret("openai_api_key"),
        tavily_api_key=get_secret("tavily_api_key"),
        google_places_api_key=get_secret("google_places_api_key"),
        budget_guard=budget_guard,
        hooks=hooks,
    )
