"""Unit tests for entity resolution: domain-based merge, fuzzy name merge, and field merge logic."""

from __future__ import annotations

from ati.core.dedup import EntityResolver, canonical_domain, normalize_name
from ati.core.models import Company, Contact, SourceRecord


def test_normalize_name_strips_legal_suffixes_and_punctuation():
    assert normalize_name("Nordic Organic Foods, Inc.") == "nordic organic foods"
    assert normalize_name("ACME GmbH") == "acme"


def test_canonical_domain_extracts_registrable_domain():
    assert canonical_domain("https://shop.example.co.uk/products") == "example.co.uk"
    assert canonical_domain("https://www.example.com/") == "example.com"


def test_canonical_domain_returns_none_for_invalid_input():
    assert canonical_domain("not a url") is None
    assert canonical_domain(None) is None


def test_resolve_merges_same_domain_candidates_from_different_pages():
    a = Company(
        name="Nordic Foods", normalized_name="nordic foods", domain="nordicfoods.se",
        sources=[SourceRecord(connector_name="tavily", source_url="https://nordicfoods.se/")],
    )
    b = Company(
        name="Nordic Foods AB", normalized_name="nordic foods ab", domain="nordicfoods.se",
        sources=[SourceRecord(connector_name="tavily", source_url="https://nordicfoods.se/contact")],
    )
    merged = EntityResolver().resolve([a, b])
    assert len(merged) == 1
    assert len(merged[0].sources) == 2


def test_resolve_keeps_different_domains_separate():
    a = Company(name="Nordic Foods", normalized_name="nordic foods", domain="nordicfoods.se")
    b = Company(name="Baltic Foods", normalized_name="baltic foods", domain="balticfoods.se")
    merged = EntityResolver().resolve([a, b])
    assert len(merged) == 2


def test_resolve_fuzzy_matches_similar_domainless_names_in_same_country():
    a = Company(
        name="Green Valley Organics", normalized_name=normalize_name("Green Valley Organics"),
        domain=None, country="Sweden",
    )
    b = Company(
        name="Green Valley Organics AB", normalized_name=normalize_name("Green Valley Organics AB"),
        domain=None, country="Sweden",
    )
    merged = EntityResolver(fuzzy_threshold=85).resolve([a, b])
    assert len(merged) == 1


def test_resolve_fuzzy_keeps_dissimilar_names_separate():
    a = Company(
        name="Green Valley Organics", normalized_name=normalize_name("Green Valley Organics"),
        domain=None, country="Sweden",
    )
    b = Company(
        name="Totally Different Company", normalized_name=normalize_name("Totally Different Company"),
        domain=None, country="Sweden",
    )
    merged = EntityResolver(fuzzy_threshold=85).resolve([a, b])
    assert len(merged) == 2


def test_resolve_fuzzy_does_not_cross_countries():
    a = Company(
        name="Green Valley Organics", normalized_name=normalize_name("Green Valley Organics"),
        domain=None, country="Sweden",
    )
    b = Company(
        name="Green Valley Organics", normalized_name=normalize_name("Green Valley Organics"),
        domain=None, country="Norway",
    )
    merged = EntityResolver(fuzzy_threshold=85).resolve([a, b])
    assert len(merged) == 2


def test_merge_unions_contacts_without_duplicate_emails():
    a = Company(contacts=[Contact(email="a@example.com", name="A")])
    b = Company(contacts=[
        Contact(email="a@example.com", name="A Duplicate"),
        Contact(email="b@example.com", name="B"),
    ])
    merged = EntityResolver.merge(a, b)
    assert {c.email for c in merged.contacts} == {"a@example.com", "b@example.com"}
    assert len(merged.contacts) == 2


def test_merge_prefers_longer_description_and_unions_tags():
    a = Company(description="Short desc", industry_tags=["food"], product_tags=[])
    b = Company(
        description="A much longer and more complete description of the business",
        industry_tags=["organic"], product_tags=["millets"],
    )
    merged = EntityResolver.merge(a, b)
    assert merged.description == b.description
    assert set(merged.industry_tags) == {"food", "organic"}
    assert set(merged.product_tags) == {"millets"}


def test_merge_concatenates_combined_text_up_to_cap():
    a = Company(combined_text="first page text")
    b = Company(combined_text="second page text")
    merged = EntityResolver.merge(a, b)
    assert "first page text" in merged.combined_text
    assert "second page text" in merged.combined_text
