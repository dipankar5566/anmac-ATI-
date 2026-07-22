"""Unit tests for the 11 lead-scoring factor functions and the LeadScorer aggregate."""

from __future__ import annotations

from ati.core.models import Company, Contact
from ati.core.scoring import (
    LeadScorer,
    ScoringContext,
    factor_buying_potential,
    factor_decision_maker_availability,
    factor_geographic_fit,
    factor_product_match,
    factor_recency,
    factor_verified_contact,
)


def test_factor_buying_potential_zero_without_keywords():
    ctx = ScoringContext(combined_text="a page about nothing relevant to trade")
    assert factor_buying_potential(Company(), ctx) == 0.0


def test_factor_buying_potential_scales_with_hits():
    ctx = ScoringContext(
        combined_text="we are an importer and wholesale distributor, sourcing for buyers"
    )
    score = factor_buying_potential(Company(), ctx)
    assert 0.0 < score <= 1.0


def test_factor_decision_maker_availability_no_contact():
    assert factor_decision_maker_availability(Company(), ScoringContext()) == 0.0


def test_factor_decision_maker_availability_top_rank_scores_high():
    company = Company(contacts=[Contact(name="A", title="Procurement Manager", title_rank=0)])
    assert factor_decision_maker_availability(company, ScoringContext()) > 0.9


def test_factor_decision_maker_availability_uses_most_senior_contact():
    company = Company(contacts=[
        Contact(name="Junior", title="Marketing Intern", title_rank=None),
        Contact(name="Senior", title="CEO", title_rank=14),
    ])
    score = factor_decision_maker_availability(company, ScoringContext())
    assert score > 0.0


def test_factor_verified_contact():
    ctx = ScoringContext()
    # Reachability-tiered: a verified email is best, but any reachable channel scores above
    # zero, and only a company with no way to reach it at all scores 0.
    verified = Company(contacts=[Contact(email="a@b.com", email_verification_status="valid")])
    unverified = Company(contacts=[Contact(email="a@b.com", email_verification_status="unknown")])
    whatsapp_only = Company(contacts=[Contact(whatsapp="+491512345678")])
    phone_only = Company(contacts=[Contact(phone="+441234567890")])
    unreachable = Company(contacts=[Contact(name="Jane Doe")])

    assert factor_verified_contact(verified, ctx) == 1.0
    assert factor_verified_contact(unverified, ctx) == 0.7
    assert factor_verified_contact(whatsapp_only, ctx) == 0.6
    assert factor_verified_contact(phone_only, ctx) == 0.5
    assert factor_verified_contact(unreachable, ctx) == 0.0
    # Tiers are strictly ordered so a better channel always wins.
    assert (
        factor_verified_contact(verified, ctx)
        > factor_verified_contact(unverified, ctx)
        > factor_verified_contact(whatsapp_only, ctx)
        > factor_verified_contact(phone_only, ctx)
        > factor_verified_contact(unreachable, ctx)
    )


def test_factor_geographic_fit_exact_match():
    ctx = ScoringContext(target_country="Sweden", worldwide_search=False)
    assert factor_geographic_fit(Company(country="Sweden"), ctx) == 1.0


def test_factor_geographic_fit_mismatch_scores_low():
    ctx = ScoringContext(target_country="Sweden", worldwide_search=False)
    # An explicitly different country is a hard miss now (deep-in-few-countries focus), not
    # a soft near-fit - it should score at or below the old "no geo signal" 0.3 floor.
    assert factor_geographic_fit(Company(country="Norway"), ctx) <= 0.1
    # A company with only sub-country geo (country unknown) still gets partial credit.
    assert factor_geographic_fit(Company(city="Gothenburg"), ctx) > 0.1


def test_factor_geographic_fit_worldwide_is_neutral():
    ctx = ScoringContext(worldwide_search=True)
    assert factor_geographic_fit(Company(country="Sweden"), ctx) == 0.5


def test_factor_product_match_exact_beats_synonym():
    exact = factor_product_match(Company(), ScoringContext(exact_product_match=True))
    synonym = factor_product_match(Company(), ScoringContext(synonym_product_match=True))
    assert exact == 1.0
    assert 0.0 < synonym < exact


def test_factor_recency_unknown_is_neutral_not_penalized():
    assert factor_recency(Company(), ScoringContext(copyright_year=None)) == 0.5


def test_factor_recency_recent_scores_higher_than_old():
    from datetime import datetime, timezone

    current_year = datetime.now(timezone.utc).year
    recent = factor_recency(Company(), ScoringContext(copyright_year=current_year))
    old = factor_recency(Company(), ScoringContext(copyright_year=current_year - 10))
    assert recent > old


def test_lead_scorer_weights_sum_to_100():
    assert sum(LeadScorer().weights.values()) == 100


def test_lead_scorer_total_within_bounds_for_strong_lead():
    scorer = LeadScorer()
    company = Company(
        country="Sweden",
        contacts=[Contact(
            name="A", title="CEO", title_rank=14, email="ceo@example.com",
            email_verification_status="valid",
        )],
    )
    ctx = ScoringContext(
        combined_text=(
            "we are an importer wholesale distributor buyer sourcing procurement "
            "purchasing organic food distributor we import fair trade usda organic"
        ),
        https=True, pages_crawled=5, copyright_year=2024, employee_count_hint=300,
        target_country="Sweden", target_company_types=["organic food distributor"],
        exact_product_match=True,
    )
    breakdown = scorer.score(company, ctx)
    assert 0 <= breakdown.total <= 100
    assert set(breakdown.factors.keys()) == set(scorer.weights.keys())
    for factor in breakdown.factors.values():
        assert 0 <= factor.contribution <= factor.weight + 1e-9


def test_lead_scorer_total_matches_sum_of_contributions():
    scorer = LeadScorer()
    breakdown = scorer.score(Company(), ScoringContext())
    assert breakdown.total == round(sum(f.contribution for f in breakdown.factors.values()), 1)


def test_lead_scorer_weak_lead_scores_lower_than_strong_lead():
    scorer = LeadScorer()
    weak = scorer.score(Company(), ScoringContext())
    strong = scorer.score(
        Company(country="Sweden", contacts=[Contact(title="CEO", title_rank=14)]),
        ScoringContext(
            combined_text="importer wholesale distributor buyer sourcing procurement",
            target_country="Sweden", exact_product_match=True,
        ),
    )
    assert strong.total > weak.total
