"""Optional Google Places connector - OFF BY DEFAULT everywhere (registry default enabled
list, AppSettings default, and the Settings UI checkbox default) because it's costly
per-call relative to the app's low ($0-30/month) budget target. Only activates when the
user has both entered a Places API key AND explicitly enabled it in Settings -> Connectors.
"""

from __future__ import annotations

import asyncio
import logging

import requests

from ati.config.constants import GOOGLE_PLACES_COST_PER_CALL_USD
from ati.connectors.base import BudgetGuard, RateLimiter, RetryableError, SearchConnector, default_retry_decorator
from ati.connectors.registry import register_connector
from ati.core.models import RawSearchResult
from ati.core.repository import ApiUsageRepository
from ati.utils.http_client import build_session

logger = logging.getLogger(__name__)
_session = build_session()

_PLACES_TEXT_SEARCH_URL = "https://maps.googleapis.com/maps/api/place/textsearch/json"


@default_retry_decorator()
def _fetch_places(query: str, api_key: str) -> dict:
    """Synchronous request wrapped in the shared retry policy: 5xx/timeouts are retried
    with backoff, while 4xx (bad key, bad request) raises immediately via raise_for_status()
    without wasting retry attempts on an error that won't resolve itself."""
    response = _session.get(_PLACES_TEXT_SEARCH_URL, params={"query": query, "key": api_key}, timeout=10)
    if response.status_code >= 500:
        raise RetryableError(f"Google Places returned HTTP {response.status_code}")
    response.raise_for_status()
    return response.json()


@register_connector("google_places")
class GooglePlacesConnector(SearchConnector):
    name = "google_places"

    def __init__(
        self,
        api_key: str | None,
        enabled: bool,
        rate_limiter: RateLimiter,
        budget_guard: BudgetGuard,
        usage_repo: ApiUsageRepository,
        search_id: int | None = None,
    ) -> None:
        super().__init__(rate_limiter, budget_guard)
        self._api_key = api_key
        self._enabled = enabled
        self._usage = usage_repo
        self._search_id = search_id

    def is_configured(self) -> bool:
        return self._enabled and bool(self._api_key)

    @property
    def estimated_cost_per_call(self) -> float:
        return GOOGLE_PLACES_COST_PER_CALL_USD

    async def search(self, query: str, max_results: int = 10) -> list[RawSearchResult]:
        if not self.is_configured():
            return []
        # Reserve the estimated cost for the whole call (see BudgetGuard) so concurrent
        # searches can't both pass the budget check before either records its spend.
        with self.budget_guard.reserve(self.estimated_cost_per_call) as granted:
            if not granted:
                logger.info("Daily budget exhausted; skipping Google Places search for %r", query)
                return []

            try:
                await self.rate_limiter.acquire()
            except Exception as exc:
                logger.info("Google Places rate/daily limit hit for %r: %s", query, exc)
                return []

            try:
                data = await asyncio.to_thread(_fetch_places, query, self._api_key)
            except (requests.RequestException, RetryableError) as exc:
                logger.error("Google Places search failed for %r: %s", query, exc)
                self._usage.log(
                    "google_places", "text_search", cost_estimate=0.0, success=False,
                    error_message=str(exc), search_id=self._search_id,
                )
                return []

            results = [
                RawSearchResult(
                    title=place.get("name", ""),
                    url=place.get("website")
                    or f"https://www.google.com/maps/place/?q=place_id:{place.get('place_id', '')}",
                    snippet=place.get("formatted_address", ""),
                    connector_name=self.name,
                )
                for place in (data.get("results") or [])[:max_results]
            ]

            self._usage.log(
                "google_places", "text_search", cost_estimate=self.estimated_cost_per_call,
                success=True, search_id=self._search_id,
            )
            return results
