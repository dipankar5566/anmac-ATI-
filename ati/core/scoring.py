"""Lead scoring engine: 11 independently-testable factor functions combined into an
explainable 0-100 score. Every factor takes a Company plus a ScoringContext (transient
signals gathered during extraction that aren't worth persisting on their own) and returns
a raw 0.0-1.0 strength, which the caller-configured weight then converts into points.

No factor here depends on a paid enrichment API - every signal comes from either the
scraped/extracted page text or the search request itself, which is what keeps this usable
within the low ($0-30/month) API budget.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from ati.config.constants import (
    BUYING_POTENTIAL_KEYWORDS,
    CERTIFICATION_KEYWORDS,
    DEFAULT_WEIGHTS,
    IMPORT_ACTIVITY_PHRASES,
    INTERNATIONAL_PRESENCE_PHRASES,
    TITLE_RANK,
    WEBSITE_QUALITY_NAV_HINTS,
)
from ati.core.models import Company, ScoreBreakdown, ScoreFactor


@dataclass
class ScoringContext:
    """Signals gathered during extraction/query-expansion that scoring needs but the
    database doesn't persist on its own (they're specific to one search's context)."""

    combined_text: str = ""  # lowercased concatenation of all scraped text for this company
    https: bool = False
    pages_crawled: int = 1
    fetch_failures: int = 0
    copyright_year: int | None = None
    employee_count_hint: int | None = None
    target_country: str | None = None
    worldwide_search: bool = False
    target_company_types: list[str] = field(default_factory=list)   # from ExpandedQuery
    target_product_keywords: list[str] = field(default_factory=list)
    exact_product_match: bool = False
    synonym_product_match: bool = False


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def factor_buying_potential(company: Company, ctx: ScoringContext) -> float:
    hits = sum(1 for kw in BUYING_POTENTIAL_KEYWORDS if kw in ctx.combined_text)
    return _clamp01(hits / 4)


def factor_industry_match(company: Company, ctx: ScoringContext) -> float:
    if not ctx.target_company_types:
        return 0.0
    hits = sum(1 for t in ctx.target_company_types if t.lower() in ctx.combined_text)
    return _clamp01(hits / 2)


def factor_import_activity(company: Company, ctx: ScoringContext) -> float:
    phrase_hits = sum(1 for p in IMPORT_ACTIVITY_PHRASES if p in ctx.combined_text)
    cert_hits = sum(1 for c in CERTIFICATION_KEYWORDS if c in ctx.combined_text)
    return _clamp01((phrase_hits + cert_hits) / 5)


def factor_decision_maker_availability(company: Company, ctx: ScoringContext) -> float:
    best = company.best_contact
    if best is None or best.title_rank is None:
        return 0.0
    return _clamp01(1.0 - (best.title_rank / len(TITLE_RANK)))


def factor_verified_contact(company: Company, ctx: ScoringContext) -> float:
    """Reachability-tiered, not just a verified-email yes/no: a company you can actually
    reach - by any channel - is the whole point of the tool, and the tiers reward the most
    actionable channel available. An MX-verified email is best; an unverified email, a
    WhatsApp number, or a phone number each still make the lead reachable."""
    contacts = company.contacts
    if any(c.email_verification_status == "valid" for c in contacts):
        return 1.0
    if any(c.email for c in contacts):
        return 0.7  # have an email, just not (yet) MX-verified
    if any(c.whatsapp for c in contacts):
        return 0.6  # a published WhatsApp number is a direct, high-intent channel
    if any(c.phone for c in contacts):
        return 0.5
    return 0.0


def factor_company_size_signal(company: Company, ctx: ScoringContext) -> float:
    score = 0.0
    if ctx.employee_count_hint:
        if ctx.employee_count_hint >= 200:
            score += 0.5
        elif ctx.employee_count_hint >= 50:
            score += 0.35
        elif ctx.employee_count_hint >= 10:
            score += 0.2
        else:
            score += 0.1
    if ctx.pages_crawled >= 4:
        score += 0.25
    elif ctx.pages_crawled >= 2:
        score += 0.15
    if ctx.copyright_year:
        age = datetime.now(timezone.utc).year - ctx.copyright_year
        if age >= 10:
            score += 0.25
        elif age >= 3:
            score += 0.15
    return _clamp01(score)


def factor_international_presence(company: Company, ctx: ScoringContext) -> float:
    hits = sum(1 for p in INTERNATIONAL_PRESENCE_PHRASES if p in ctx.combined_text)
    return _clamp01(hits / 3)


def factor_website_quality(company: Company, ctx: ScoringContext) -> float:
    score = 0.0
    if ctx.https:
        score += 0.4
    if ctx.fetch_failures == 0:
        score += 0.3
    nav_hits = sum(1 for h in WEBSITE_QUALITY_NAV_HINTS if h in ctx.combined_text)
    score += _clamp01(nav_hits / len(WEBSITE_QUALITY_NAV_HINTS)) * 0.3
    return _clamp01(score)


def factor_recency(company: Company, ctx: ScoringContext) -> float:
    if not ctx.copyright_year:
        return 0.5  # unknown - neutral, neither rewarded nor penalized
    age = datetime.now(timezone.utc).year - ctx.copyright_year
    if age <= 1:
        return 1.0
    if age <= 3:
        return 0.7
    if age <= 6:
        return 0.4
    return 0.1


def factor_geographic_fit(company: Company, ctx: ScoringContext) -> float:
    if ctx.worldwide_search or not ctx.target_country:
        return 0.5
    if company.country and company.country.lower() == ctx.target_country.lower():
        return 1.0
    if company.country:
        # Explicitly a *different* country than the one being targeted (e.g. a foreign
        # competitor listed on a directory whose per-company location we trusted over the
        # search filter). Going deep in a few countries makes this a real miss, not a
        # near-fit - penalize hard rather than the old soft 0.3.
        return 0.1
    if company.state_region or company.city:
        return 0.6
    return 0.3


def factor_product_match(company: Company, ctx: ScoringContext) -> float:
    if ctx.exact_product_match:
        return 1.0
    if ctx.synonym_product_match:
        return 0.7
    if ctx.target_product_keywords and any(
        kw.lower() in ctx.combined_text for kw in ctx.target_product_keywords
    ):
        return 0.5
    return 0.0


FACTOR_FUNCTIONS: dict[str, Callable[[Company, ScoringContext], float]] = {
    "buying_potential": factor_buying_potential,
    "industry_match": factor_industry_match,
    "import_activity": factor_import_activity,
    "decision_maker_availability": factor_decision_maker_availability,
    "verified_contact": factor_verified_contact,
    "company_size_signal": factor_company_size_signal,
    "international_presence": factor_international_presence,
    "website_quality": factor_website_quality,
    "recency": factor_recency,
    "geographic_fit": factor_geographic_fit,
    "product_match": factor_product_match,
}


class LeadScorer:
    """Computes an explainable 0-100 lead score from the 11 weighted factors above."""

    def __init__(self, weights: dict[str, float] | None = None) -> None:
        self.weights = weights or DEFAULT_WEIGHTS

    def score(self, company: Company, ctx: ScoringContext) -> ScoreBreakdown:
        factors: dict[str, ScoreFactor] = {}
        total = 0.0
        for name, weight in self.weights.items():
            func = FACTOR_FUNCTIONS[name]
            raw = _clamp01(func(company, ctx))
            contribution = raw * weight
            factors[name] = ScoreFactor(raw=raw, weight=weight, contribution=contribution)
            total += contribution
        return ScoreBreakdown(total=round(total, 1), factors=factors)
