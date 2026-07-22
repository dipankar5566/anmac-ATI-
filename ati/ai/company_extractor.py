"""Identifies individual companies mentioned on a page - this replaces the old "derive
the company name from the page's <title>" heuristic, which broke down on the pages that
actually dominate general web search results for a product+geography query: B2B directory/
marketplace pages that list dozens of buyer companies on one page, and news/trade articles
that mention companies in passing. A single AI call per page handles both that case and an
individual company's own website uniformly - the model decides which kind of page it's
looking at and returns one or many company mentions accordingly.

Cached by content hash (like ai.summarizer), so a repeat search hitting the same unchanged
page never re-spends on identifying the same companies twice.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from ati.ai.cache import AiCache
from ati.ai.client import OpenAIClient
from ati.ai.prompts import COMPANY_IDENTIFICATION_SYSTEM, build_company_identification_prompt
from ati.config.constants import CACHE_TTL_DAYS


@dataclass
class CompanyMention:
    name: str
    website_url: str | None = None
    location: str | None = None
    from_directory_page: bool = False


def identify_companies(url: str, text: str, client: OpenAIClient, cache: AiCache) -> list[CompanyMention]:
    """Returns every distinct company mentioned on this page - one entry for an individual
    company's own site, several for a directory/listing page. Returns an empty list if the
    AI is unavailable/over budget or the page names nothing usable; callers must fall back
    gracefully (see ati.orchestration.search_pipeline)."""
    if not text or not text.strip():
        return []

    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    cache_key = f"company_id:{content_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return [CompanyMention(**c) for c in cached.get("companies", [])]

    result = client.chat_json(
        "company_identification", COMPANY_IDENTIFICATION_SYSTEM, build_company_identification_prompt(url, text)
    )
    if not result or not result.get("companies"):
        return []

    is_directory = bool(result.get("is_directory_page", False))
    mentions = [
        CompanyMention(
            name=str(c.get("name") or "").strip(),
            website_url=(c.get("website_url") or None),
            location=(c.get("location") or None),
            from_directory_page=is_directory,
        )
        for c in result["companies"]
        if c.get("name")
    ]

    cache.set(
        cache_key, "company_identification",
        {"companies": [m.__dict__ for m in mentions]},
        ttl_days=CACHE_TTL_DAYS["search_result"],
    )
    return mentions
