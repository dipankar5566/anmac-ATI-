"""Tavily Search connector - the primary lead-discovery connector.

Tavily is purpose-built for AI-agent search: results come back with pre-cleaned content
rather than raw HTML, which is why it replaces both a general web-search API and most of
a hand-rolled scraper here (see ati.connectors.content_fetcher for the companion Extract
call used when a specific page needs deeper text than the search result already returned).

search_within_domain() restricts results to one company's own domain (via Tavily's
include_domains parameter) - used by the search pipeline to find a company's own /contact
or /team page once the company itself has been identified, rather than settling for
whatever page a general search happened to surface first.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging

from tavily import TavilyClient

from ati.config.constants import CACHE_TTL_DAYS, TAVILY_COST_PER_CREDIT_USD
from ati.connectors.base import BudgetGuard, RateLimiter, SearchConnector
from ati.connectors.registry import register_connector
from ati.core.models import RawSearchResult
from ati.core.repository import ApiUsageRepository, CacheRepository

logger = logging.getLogger(__name__)


def _cache_key(query: str, max_results: int, include_domains: tuple[str, ...] = ()) -> str:
    raw = f"tavily:search:{query}:{max_results}:{','.join(include_domains)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@register_connector("tavily")
class TavilySearchConnector(SearchConnector):
    name = "tavily"

    def __init__(
        self,
        api_key: str | None,
        rate_limiter: RateLimiter,
        budget_guard: BudgetGuard,
        cache_repo: CacheRepository,
        usage_repo: ApiUsageRepository,
        search_id: int | None = None,
    ) -> None:
        super().__init__(rate_limiter, budget_guard)
        self._api_key = api_key
        self._client = TavilyClient(api_key=api_key) if api_key else None
        self._cache = cache_repo
        self._usage = usage_repo
        self._search_id = search_id

    def is_configured(self) -> bool:
        return self._client is not None

    @property
    def estimated_cost_per_call(self) -> float:
        return TAVILY_COST_PER_CREDIT_USD  # ~1 basic-search credit

    async def search(self, query: str, max_results: int = 10) -> list[RawSearchResult]:
        return await self._search(query, max_results)

    async def search_within_domain(
        self, domain: str, query: str, max_results: int = 3
    ) -> list[RawSearchResult]:
        """Search restricted to one company's own domain - used to locate its contact/
        team page once the company itself has already been identified."""
        return await self._search(query, max_results, include_domains=(domain,))

    async def _search(
        self, query: str, max_results: int, include_domains: tuple[str, ...] = ()
    ) -> list[RawSearchResult]:
        if not self.is_configured():
            logger.warning("Tavily connector used without an API key configured")
            return []

        cache_key = _cache_key(query, max_results, include_domains)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return [RawSearchResult(**item) for item in cached]

        # Reserve the estimated cost for the whole call so concurrent searches can't each
        # pass the budget check before any of them records its spend (see BudgetGuard).
        with self.budget_guard.reserve(self.estimated_cost_per_call) as granted:
            if not granted:
                logger.info("Daily budget exhausted; skipping Tavily search for %r", query)
                return []

            try:
                await self.rate_limiter.acquire()
            except Exception as exc:  # RateLimitExceeded
                logger.info("Tavily rate/daily limit hit for %r: %s", query, exc)
                return []

            search_kwargs = dict(query=query, max_results=max_results, include_raw_content=True)
            if include_domains:
                search_kwargs["include_domains"] = list(include_domains)

            try:
                response = await asyncio.to_thread(self._client.search, **search_kwargs)
            except Exception as exc:
                logger.error("Tavily search failed for %r: %s", query, exc)
                self._usage.log(
                    "tavily", "search", cost_estimate=0.0, success=False,
                    error_message=str(exc), search_id=self._search_id,
                )
                return []

            results = [
                RawSearchResult(
                    title=item.get("title", "") or "",
                    url=item.get("url", "") or "",
                    snippet=(item.get("content") or "")[:500],
                    connector_name=self.name,
                    raw_content=item.get("raw_content"),
                )
                for item in response.get("results", [])
            ]

            self._usage.log(
                "tavily", "search", cost_estimate=self.estimated_cost_per_call,
                success=True, search_id=self._search_id,
            )
            self._cache.set(
                cache_key, self.name, [r.__dict__ for r in results],
                ttl_days=CACHE_TTL_DAYS["search_result"],
            )
            return results
