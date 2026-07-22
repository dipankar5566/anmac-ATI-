"""Entity resolution: turn a batch of raw, possibly-overlapping extracted company candidates
into a deduplicated set. Primary key is the canonical registrable domain; candidates without
a resolvable domain fall back to fuzzy name matching (rapidfuzz), scoped to the same country
to avoid merging unrelated same-named companies in different markets.
"""

from __future__ import annotations

import re

import tldextract
from rapidfuzz import fuzz

from ati.config.constants import DEFAULT_DEDUP_FUZZY_THRESHOLD
from ati.core.models import Company

_LEGAL_SUFFIXES = re.compile(
    r"\b(incorporated|inc|llc|ltd|limited|gmbh|sarl|sa|bv|nv|plc|corp|corporation|"
    r"company|co|pte|pvt|ag|kg|oy|ab|srl|spa)\b\.?",
    re.IGNORECASE,
)
_NON_WORD = re.compile(r"[^\w\s]")
_WHITESPACE = re.compile(r"\s+")

# Cap on Company.combined_text after merging multiple sources' text - bounds both the
# scoring keyword scan and the AI summary prompt (which itself further truncates to 6000
# chars), so a company found via many pages never balloons memory/cost unboundedly.
_COMBINED_TEXT_CAP = 12_000


def normalize_name(name: str) -> str:
    """Lowercase, strip legal-entity suffixes and punctuation, for dedup/fuzzy matching."""
    normalized = name.lower().strip()
    normalized = _LEGAL_SUFFIXES.sub("", normalized)
    normalized = _NON_WORD.sub("", normalized)
    normalized = _WHITESPACE.sub(" ", normalized).strip()
    return normalized


def canonical_domain(url_or_domain: str | None) -> str | None:
    """Extract the registrable domain (e.g. 'shop.example.co.uk' -> 'example.co.uk')."""
    if not url_or_domain:
        return None
    extracted = tldextract.extract(url_or_domain)
    if not extracted.domain or not extracted.suffix:
        return None
    return f"{extracted.domain}.{extracted.suffix}".lower()


class EntityResolver:
    """Merges a batch of freshly-extracted Company candidates into deduplicated leads."""

    def __init__(self, fuzzy_threshold: int = DEFAULT_DEDUP_FUZZY_THRESHOLD) -> None:
        self.fuzzy_threshold = fuzzy_threshold

    def resolve(self, candidates: list[Company]) -> list[Company]:
        """Group by domain first, then fuzzy-match the remaining domain-less candidates."""
        by_domain: dict[str, Company] = {}
        domainless: list[Company] = []

        for candidate in candidates:
            if candidate.domain:
                if candidate.domain in by_domain:
                    by_domain[candidate.domain] = self.merge(by_domain[candidate.domain], candidate)
                else:
                    by_domain[candidate.domain] = candidate
            else:
                domainless.append(candidate)

        merged = list(by_domain.values())

        for candidate in domainless:
            match_index = self._find_fuzzy_match_index(candidate, merged)
            if match_index is not None:
                merged[match_index] = self.merge(merged[match_index], candidate)
            else:
                merged.append(candidate)

        return merged

    def _find_fuzzy_match_index(self, candidate: Company, pool: list[Company]) -> int | None:
        best_index: int | None = None
        best_score = 0.0
        for index, existing in enumerate(pool):
            if candidate.country and existing.country and candidate.country != existing.country:
                continue
            score = fuzz.token_sort_ratio(candidate.normalized_name, existing.normalized_name)
            if score > best_score:
                best_score = score
                best_index = index
        if best_score >= self.fuzzy_threshold:
            return best_index
        return None

    @staticmethod
    def merge(primary: Company, secondary: Company) -> Company:
        """Merge `secondary` into `primary` in place and return it. Keeps the more complete
        value for scalar fields, unions tag lists, and unions contacts/sources without
        duplicate emails/URLs."""
        if len(secondary.name or "") > len(primary.name or ""):
            primary.name = secondary.name
        if not primary.website_url and secondary.website_url:
            primary.website_url = secondary.website_url
        if not primary.domain and secondary.domain:
            primary.domain = secondary.domain
        if not primary.country and secondary.country:
            primary.country = secondary.country
        if not primary.state_region and secondary.state_region:
            primary.state_region = secondary.state_region
        if not primary.city and secondary.city:
            primary.city = secondary.city
        if len(secondary.description or "") > len(primary.description or ""):
            primary.description = secondary.description
        if secondary.company_size_signal is not None and (
            primary.company_size_signal is None
            or secondary.company_size_signal > primary.company_size_signal
        ):
            primary.company_size_signal = secondary.company_size_signal

        primary.industry_tags = sorted(set(primary.industry_tags) | set(secondary.industry_tags))
        primary.product_tags = sorted(set(primary.product_tags) | set(secondary.product_tags))

        if secondary.combined_text and secondary.combined_text not in primary.combined_text:
            joined = f"{primary.combined_text}\n{secondary.combined_text}".strip()
            primary.combined_text = joined[:_COMBINED_TEXT_CAP]

        existing_emails = {c.email.lower() for c in primary.contacts if c.email}
        for contact in secondary.contacts:
            if contact.email and contact.email.lower() in existing_emails:
                continue
            primary.contacts.append(contact)
            if contact.email:
                existing_emails.add(contact.email.lower())

        existing_urls = {s.source_url for s in primary.sources}
        for source in secondary.sources:
            if source.source_url in existing_urls:
                continue
            primary.sources.append(source)
            existing_urls.add(source.source_url)

        return primary
