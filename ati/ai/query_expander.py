"""Turns a raw SearchQueryInput into an ExpandedQuery via one cached OpenAI call, so a
query like "Organic Millet Importer Sweden" automatically fans out into the company types
a human researcher would think to search for - organic food companies, retailers,
wholesalers, distributors, health food stores, etc. - without the user listing each one.

Cached for 30 days per unique input combination (see config.constants.CACHE_TTL_DAYS),
since the same product+geography expansion rarely needs to change day to day.
"""

from __future__ import annotations

import logging

from ati.ai.cache import AiCache, cache_key_for
from ati.ai.client import OpenAIClient
from ati.ai.prompts import QUERY_EXPANSION_SYSTEM, build_query_expansion_prompt
from ati.config.constants import CACHE_TTL_DAYS, LOCAL_LANGUAGE_BY_COUNTRY, WORLDWIDE_LABEL
from ati.core.models import ExpandedQuery, SearchQueryInput


def local_language_for(query_input: SearchQueryInput) -> str | None:
    """The market's main business language worth also searching in, or None. Only for a
    specific single-country search - a Worldwide run spans too many languages to target one."""
    if query_input.worldwide or not query_input.country:
        return None
    return LOCAL_LANGUAGE_BY_COUNTRY.get(query_input.country.strip().lower())

logger = logging.getLogger(__name__)


def _fallback_expansion(product: str, geo_terms: list[str], original_input: str) -> ExpandedQuery:
    """Used when the AI is unavailable/over budget - a plain product+geography search still
    runs, just without the AI-driven synonym fan-out. `original_input` is passed in (rather
    than rebuilt here) so it stays consistent with the AI-success path, including correctly
    reflecting a Worldwide search rather than silently dropping that context."""
    geo = " ".join(geo_terms)
    base_query = f"{product} importer {geo}".strip()
    return ExpandedQuery(
        original_input=original_input,
        search_queries=[
            base_query,
            f"{product} distributor {geo}".strip(),
            f"{product} wholesale supplier {geo}".strip(),
        ],
        target_company_types=["importer", "distributor", "wholesaler"],
        industry_filters=[product],
    )


def expand_query(query_input: SearchQueryInput, client: OpenAIClient, cache: AiCache) -> ExpandedQuery:
    product = query_input.custom_product or query_input.product or "food product"
    geo_terms = [t for t in [query_input.city, query_input.state_region, query_input.country] if t]
    geo_label = WORLDWIDE_LABEL if query_input.worldwide else " ".join(geo_terms)
    original_input = f"{product} {geo_label} {query_input.free_text}".strip()

    local_language = local_language_for(query_input)
    payload = {
        "product": product,
        "country": query_input.country,
        "state_region": query_input.state_region,
        "city": query_input.city,
        "worldwide": query_input.worldwide,
        "free_text": query_input.free_text,
        "local_language": local_language,
    }
    cache_key = cache_key_for("query_expansion", payload)
    cached = cache.get(cache_key)
    if cached is not None:
        return ExpandedQuery(
            original_input=original_input,
            search_queries=cached.get("search_queries", []),
            target_company_types=cached.get("target_company_types", []),
            industry_filters=cached.get("industry_filters", []),
        )

    prompt = build_query_expansion_prompt(
        product,
        query_input.country,
        query_input.state_region,
        query_input.city,
        query_input.worldwide,
        query_input.free_text,
        local_language,
    )
    result = client.chat_json("query_expansion", QUERY_EXPANSION_SYSTEM, prompt)
    if not result or not result.get("search_queries"):
        logger.info("Query expansion unavailable; falling back to a plain product+geo search")
        return _fallback_expansion(product, [] if query_input.worldwide else geo_terms, original_input)

    expanded = ExpandedQuery(
        original_input=original_input,
        search_queries=result.get("search_queries") or [],
        target_company_types=result.get("target_company_types") or [],
        industry_filters=result.get("industry_filters") or [],
    )
    cache.set(
        cache_key,
        "query_expansion",
        {
            "search_queries": expanded.search_queries,
            "target_company_types": expanded.target_company_types,
            "industry_filters": expanded.industry_filters,
        },
        ttl_days=CACHE_TTL_DAYS["query_expansion"],
    )
    return expanded
