"""Lightweight content checks on prompt wording. These can't verify AI behavior (that
needs a live call), but they lock in the specific exclusion instructions added after real
searches surfaced false-positive "companies" - people from contact-lookup profile pages,
unrelated businesses, and competing Indian exporters mentioned in passing - so a future
edit can't silently drop them.
"""

from __future__ import annotations

from ati.ai.prompts import (
    COMPANY_IDENTIFICATION_SYSTEM,
    build_query_expansion_prompt,
    build_summary_prompt,
)


def test_query_expansion_prompt_requests_local_language_when_given():
    prompt = build_query_expansion_prompt(
        "millets", "Germany", None, None, False, "", local_language="German"
    )
    assert "German" in prompt
    # And omits the instruction entirely when no local language applies (e.g. worldwide).
    plain = build_query_expansion_prompt("millets", None, None, None, True, "")
    assert "half of the search_queries" not in plain


def test_summary_prompt_includes_domain_signal_when_known():
    prompt = build_summary_prompt("Aachi Foods", "India", "spices", "some page text", domain="aachi.in")
    assert "aachi.in" in prompt
    # The buyer/competitor guidance calls out the .in / India-based exporter signal.
    assert ".in" in prompt and "competitor" in prompt.lower()


def test_company_identification_excludes_individual_people():
    assert "not a company" in COMPANY_IDENTIFICATION_SYSTEM.lower() or "individual people" in COMPANY_IDENTIFICATION_SYSTEM.lower()


def test_company_identification_excludes_unrelated_businesses():
    assert "market-research" in COMPANY_IDENTIFICATION_SYSTEM.lower()


def test_company_identification_excludes_indian_competitors():
    assert "india" in COMPANY_IDENTIFICATION_SYSTEM.lower()
    assert "competitors" in COMPANY_IDENTIFICATION_SYSTEM.lower()
