"""Fetches clean text for one specific URL via Tavily's Extract endpoint.

Used by the extraction stage when a page discovered in search results (e.g. a linked
/contact or /team page) needs deeper text than what the original search hit already
returned in raw_content. This is what replaces a hand-rolled, robots.txt-aware crawler.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging

from tavily import TavilyClient

from ati.config.constants import CACHE_TTL_DAYS
from ati.connectors.base import BudgetGuard, RateLimiter
from ati.core.repository import ApiUsageRepository, CacheRepository

logger = logging.getLogger(__name__)

_ESTIMATED_COST_PER_CALL = 0.008  # ~1 extract credit


class ContentFetcher:
    def __init__(
        self,
        api_key: str | None,
        rate_limiter: RateLimiter,
        budget_guard: BudgetGuard,
        cache_repo: CacheRepository,
        usage_repo: ApiUsageRepository,
        search_id: int | None = None,
    ) -> None:
        self._client = TavilyClient(api_key=api_key) if api_key else None
        self.rate_limiter = rate_limiter
        self.budget_guard = budget_guard
        self._cache = cache_repo
        self._usage = usage_repo
        self._search_id = search_id

    def is_configured(self) -> bool:
        return self._client is not None

    async def fetch(self, url: str) -> str | None:
        """Return cleaned page text for `url`, or None if unavailable/over budget."""
        if not self.is_configured():
            return None

        cache_key = hashlib.sha256(f"tavily:extract:{url}".encode("utf-8")).hexdigest()
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached.get("content")

        if not self.budget_guard.can_spend(_ESTIMATED_COST_PER_CALL):
            return None

        try:
            await self.rate_limiter.acquire()
        except Exception as exc:
            logger.info("Content fetcher rate/daily limit hit for %s: %s", url, exc)
            return None

        try:
            response = await asyncio.to_thread(self._client.extract, urls=[url])
        except Exception as exc:
            logger.warning("Tavily extract failed for %s: %s", url, exc)
            self._usage.log(
                "tavily", "extract", cost_estimate=0.0, success=False,
                error_message=str(exc), search_id=self._search_id,
            )
            return None

        results = response.get("results") or []
        content = results[0].get("raw_content") if results else None

        self._usage.log(
            "tavily", "extract", cost_estimate=_ESTIMATED_COST_PER_CALL,
            success=True, search_id=self._search_id,
        )
        if content:
            self._cache.set(
                cache_key, "tavily", {"content": content}, ttl_days=CACHE_TTL_DAYS["search_result"]
            )
        return content
