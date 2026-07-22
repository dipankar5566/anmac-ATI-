"""Generates the per-company AI summary (what they import, why they might buy from India,
risk/opportunity level) from extracted page text.

Cached by a hash of the page content itself (not just the company), so a repeat search
that hits the same unchanged page never re-spends on regenerating the same summary - AI
spend scales with unique/changed content, not with total search volume.
"""

from __future__ import annotations

import hashlib

from ati.ai.cache import AiCache
from ati.ai.client import OpenAIClient
from ati.ai.prompts import SUMMARY_SYSTEM, build_summary_prompt
from ati.config.constants import CACHE_TTL_DAYS
from ati.core.models import AiSummary


def summarize_company(
    company_name: str,
    country: str | None,
    product: str,
    page_text: str,
    client: OpenAIClient,
    cache: AiCache,
    domain: str | None = None,
) -> AiSummary | None:
    if not page_text or not page_text.strip():
        return None

    # Domain is part of the cache key: the same page text with vs. without a known domain
    # can legitimately produce a different is_plausible_buyer verdict, so they mustn't
    # collide on one cached entry.
    content_hash = hashlib.sha256(f"{domain or ''}\n{page_text}".encode("utf-8")).hexdigest()
    cache_key = f"summary:{content_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return AiSummary.from_json_dict(cached)

    prompt = build_summary_prompt(company_name, country, product, page_text, domain)
    result = client.chat_json("summary", SUMMARY_SYSTEM, prompt)
    if not result:
        return None

    summary = AiSummary.from_json_dict(result)
    cache.set(
        cache_key, "summary", summary.to_json_dict(),
        ttl_days=CACHE_TTL_DAYS["summary"], model_used=client.model,
    )
    return summary
