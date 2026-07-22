"""Extracts named contacts (people + job titles, in any language) from a page's text.

Used as a fallback specifically when the app's cheap, English-only regex matching
(ati.core.extraction.DecisionMakerMatcher) finds no named contact on a page - e.g. a
German company's own contact page using "Einkaufsleiter" instead of "Procurement
Manager". Only invoked when the free method already came up empty (see
ati.orchestration.search_pipeline._populate_contacts_with_ai_fallback), so the added AI
cost is proportional to genuine language-coverage gaps rather than applied to every page.

Cached by content hash (like ai.summarizer/ai.company_extractor), so a repeat search
hitting the same unchanged page never re-spends on identifying the same contacts twice.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from ati.ai.cache import AiCache
from ati.ai.client import OpenAIClient
from ati.ai.prompts import CONTACT_IDENTIFICATION_SYSTEM, build_contact_identification_prompt
from ati.config.constants import CACHE_TTL_DAYS, TITLE_RANK


@dataclass
class ExtractedContact:
    name: str
    mapped_title: str | None = None
    raw_title: str | None = None
    email: str | None = None


def identify_contacts(text: str, client: OpenAIClient, cache: AiCache) -> list[ExtractedContact]:
    """Returns every named person with a stated role found on this page. Returns an empty
    list if the AI is unavailable/over budget or nothing is identifiable - callers must
    treat this as "no additional contacts found", not an error."""
    if not text or not text.strip():
        return []

    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    cache_key = f"contact_id:{content_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return [ExtractedContact(**c) for c in cached.get("contacts", [])]

    result = client.chat_json(
        "contact_identification", CONTACT_IDENTIFICATION_SYSTEM,
        build_contact_identification_prompt(text, TITLE_RANK),
    )
    if not result or not result.get("contacts"):
        return []

    contacts = [
        ExtractedContact(
            name=str(c.get("name") or "").strip(),
            mapped_title=(c.get("mapped_title") or None),
            raw_title=(c.get("raw_title") or None),
            email=(c.get("email") or None),
        )
        for c in result["contacts"]
        if c.get("name")
    ]

    cache.set(
        cache_key, "contact_identification",
        {"contacts": [c.__dict__ for c in contacts]},
        ttl_days=CACHE_TTL_DAYS["search_result"],
    )
    return contacts
