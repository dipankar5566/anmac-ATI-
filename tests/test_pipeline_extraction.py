"""Unit tests for the search pipeline's extraction/dedup-adjacent orchestration logic:
building companies from AI-identified mentions (single-site vs. directory-listing), the
graceful no-AI fallback (including the known-directory-domain skip), the candidate cap,
and the deepen-contacts follow-up search. Connectors and the AI client are mocked
throughout, so these never make real network calls.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from ati.config.settings import AppSettings
from ati.connectors.base import BudgetGuard
from ati.core.db import DatabaseManager
from ati.core.models import Company, Contact, RawSearchResult, SearchQueryInput
from ati.core.repository import ApiUsageRepository
from ati.orchestration.search_pipeline import SearchPipeline, _MAX_CANDIDATE_MULTIPLIER


def _make_pipeline(db: DatabaseManager) -> SearchPipeline:
    settings = AppSettings()
    budget_guard = BudgetGuard(ApiUsageRepository(db), daily_budget_usd=100.0)
    return SearchPipeline(
        db=db, settings=settings, openai_api_key=None, tavily_api_key=None,
        google_places_api_key=None, budget_guard=budget_guard,
    )


def _mock_openai_client(chat_json_return):
    client = MagicMock()
    client.chat_json.return_value = chat_json_return
    return client


def _mock_content_fetcher(fetch_return=None):
    fetcher = MagicMock()
    fetcher.fetch = AsyncMock(return_value=fetch_return)
    return fetcher


def _mock_openai_client_by_operation(responses: dict[str, object]):
    """Returns a different chat_json() response per operation - needed to test flows that
    call both company_identification and contact_identification in the same pipeline run."""
    client = MagicMock()
    client.chat_json.side_effect = lambda operation, *_args, **_kwargs: responses.get(operation)
    return client


async def test_extract_candidates_expands_directory_page_into_multiple_companies(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    openai_client = _mock_openai_client({
        "is_directory_page": True,
        "companies": [
            {"name": "Baltic Imports", "website_url": "https://balticimports.com", "location": "Latvia"},
            {"name": "Nordic Trading Co", "website_url": None, "location": "Sweden"},
        ],
    })
    raw_results = [RawSearchResult(
        title="Find Global Millet Buyers", url="https://directory.example.com/buyers/millet",
        connector_name="tavily", raw_content="A" * 300,
    )]
    query_input = SearchQueryInput(product="Millets", worldwide=True, max_results=10)

    candidates = await pipeline._extract_candidates(
        raw_results, _mock_content_fetcher(), query_input, openai_client, lambda e: None
    )

    assert len(candidates) == 2
    assert {c.name for c in candidates} == {"Baltic Imports", "Nordic Trading Co"}
    # Directory-derived candidates must NOT run regex extraction over the shared directory
    # page text - that would misattribute one listed company's contact info to another.
    assert all(c.contacts == [] for c in candidates)


async def test_extract_candidates_single_site_runs_full_contact_extraction(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    openai_client = _mock_openai_client({
        "is_directory_page": False,
        "companies": [{"name": "Nordic Organic Foods AB", "website_url": None, "location": "Sweden"}],
    })
    raw_results = [RawSearchResult(
        title="Nordic Organic Foods AB - Home", url="https://www.nordicorganicfoods.se",
        connector_name="tavily",
        raw_content=(
            "Nordic Organic Foods AB. Contact: info@nordicorganicfoods.se. "
            "Anna Berg, Procurement Manager."
        ),
    )]
    query_input = SearchQueryInput(product="Millets", country="Sweden", max_results=10)

    candidates = await pipeline._extract_candidates(
        raw_results, _mock_content_fetcher(), query_input, openai_client, lambda e: None
    )

    assert len(candidates) == 1
    company = candidates[0]
    assert company.name == "Nordic Organic Foods AB"
    assert any(c.email == "info@nordicorganicfoods.se" for c in company.contacts)
    assert any(c.title == "Procurement Manager" for c in company.contacts)


async def test_extract_candidates_skips_known_directory_domain_when_ai_unavailable(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    openai_client = _mock_openai_client(None)  # AI unavailable
    raw_results = [RawSearchResult(
        title="Millet Buyers & Importers in Germany",
        url="https://www.go4worldbusiness.com/buyers/germany/millet.html",
        connector_name="tavily", raw_content="A" * 300,
    )]
    query_input = SearchQueryInput(product="Millets", country="Germany", max_results=10)

    candidates = await pipeline._extract_candidates(
        raw_results, _mock_content_fetcher(), query_input, openai_client, lambda e: None
    )

    assert candidates == []  # a missing lead beats a garbage one named after the directory


async def test_extract_candidates_falls_back_to_title_for_unknown_domain_when_ai_unavailable(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    openai_client = _mock_openai_client(None)
    raw_results = [RawSearchResult(
        title="Nordic Organic Foods AB - Home", url="https://www.nordicorganicfoods.se",
        connector_name="tavily", raw_content="A" * 300,
    )]
    query_input = SearchQueryInput(product="Millets", country="Sweden", max_results=10)

    candidates = await pipeline._extract_candidates(
        raw_results, _mock_content_fetcher(), query_input, openai_client, lambda e: None
    )

    assert len(candidates) == 1
    assert candidates[0].name == "Nordic Organic Foods AB"


async def test_extract_candidates_respects_candidate_cap(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    many_companies = [{"name": f"Company {i}", "website_url": None, "location": None} for i in range(20)]
    openai_client = _mock_openai_client({"is_directory_page": True, "companies": many_companies})
    raw_results = [RawSearchResult(
        title="Huge directory", url="https://directory.example.com/list",
        connector_name="tavily", raw_content="A" * 300,
    )]
    query_input = SearchQueryInput(product="Millets", country="Germany", max_results=5)

    candidates = await pipeline._extract_candidates(
        raw_results, _mock_content_fetcher(), query_input, openai_client, lambda e: None
    )

    assert len(candidates) <= 5 * _MAX_CANDIDATE_MULTIPLIER


async def test_verify_emails_dedups_and_returns_map(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    verifier = MagicMock()
    verifier.verify.side_effect = lambda email: ("valid", True)
    pipeline._email_verifier = verifier

    companies = [
        Company(name="A", contacts=[Contact(email="x@a.com"), Contact(email="x@a.com")]),  # dup email
        Company(name="B", contacts=[Contact(email="y@b.com"), Contact(phone="+441234567890")]),
    ]
    result = await pipeline._verify_emails(companies)

    assert result == {"x@a.com": ("valid", True), "y@b.com": ("valid", True)}
    assert verifier.verify.call_count == 2  # deduped by email; the phone-only contact is skipped


async def test_verify_emails_empty_when_no_emails(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    pipeline._email_verifier = MagicMock()
    result = await pipeline._verify_emails([Company(name="A", contacts=[Contact(phone="+441234567890")])])
    assert result == {}
    pipeline._email_verifier.verify.assert_not_called()


async def test_estimate_cost_accounts_for_deepen_and_scales_with_scope(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    single = await pipeline.estimate_cost(SearchQueryInput(country="Germany", max_results=50))
    worldwide = await pipeline.estimate_cost(SearchQueryInput(worldwide=True, max_results=50))

    for key in (
        "tavily_estimated_usd", "openai_estimated_usd",
        "total_estimated_usd", "remaining_budget_today",
    ):
        assert key in single
    assert single["total_estimated_usd"] > 0
    # A Worldwide run fans out into more sub-queries, so it must estimate higher Tavily spend.
    assert worldwide["tavily_estimated_usd"] > single["tavily_estimated_usd"]


async def test_deepen_contacts_skips_companies_that_already_have_an_email(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    tavily = MagicMock()
    tavily.is_configured.return_value = True
    tavily.search_within_domain = AsyncMock(return_value=[])

    company = Company(
        name="Has Email Co", domain="hasemail.com",
        contacts=[Contact(email="already@hasemail.com")],
    )
    await pipeline._deepen_contacts(
        [company], tavily, _mock_content_fetcher(), _mock_openai_client(None),
        SearchQueryInput(country="Germany"), lambda e: None,
    )

    tavily.search_within_domain.assert_not_called()


async def test_deepen_contacts_finds_email_via_domain_scoped_search(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    tavily = MagicMock()
    tavily.is_configured.return_value = True
    tavily.search_within_domain = AsyncMock(return_value=[RawSearchResult(
        title="Contact Us", url="https://noemail.com/contact", connector_name="tavily",
        raw_content="Contact us: sales@noemail.com. Priya Rao, Sourcing Manager.",
    )])

    company = Company(name="No Email Co", domain="noemail.com", combined_text="No Email Co homepage text")
    await pipeline._deepen_contacts(
        [company], tavily, _mock_content_fetcher(), _mock_openai_client(None),
        SearchQueryInput(country="Germany"), lambda e: None,
    )

    assert tavily.search_within_domain.called
    assert any(c.email == "sales@noemail.com" for c in company.contacts)
    assert any(c.title == "Sourcing Manager" for c in company.contacts)


async def test_deepen_contacts_falls_back_to_name_search_without_a_domain(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    tavily = MagicMock()
    tavily.is_configured.return_value = True
    tavily.search = AsyncMock(return_value=[RawSearchResult(
        title="No Domain Co - Contact", url="https://nodomainco.com/contact", connector_name="tavily",
        raw_content="No Domain Co. Email: hello@nodomainco.com.",
    )])

    company = Company(name="No Domain Co", domain=None, combined_text="Found in a directory listing.")
    await pipeline._deepen_contacts(
        [company], tavily, _mock_content_fetcher(), _mock_openai_client(None),
        SearchQueryInput(country="Germany"), lambda e: None,
    )

    assert tavily.search.called
    assert any(c.email == "hello@nodomainco.com" for c in company.contacts)
    assert company.domain == "nodomainco.com"  # discovered domain gets backfilled


async def test_extract_candidates_uses_ai_fallback_for_non_english_titles(db: DatabaseManager):
    # Regression test from a real live search: German company contact pages use titles
    # like "Einkaufsleiter" that the English-only regex matcher can't recognize - the AI
    # contact-extraction fallback should still find the named decision-maker.
    pipeline = _make_pipeline(db)
    openai_client = _mock_openai_client_by_operation({
        "company_identification": {
            "is_directory_page": False,
            "companies": [{"name": "Bauck Mühle GmbH & Co.", "website_url": None, "location": "Germany"}],
        },
        "contact_identification": {
            "contacts": [{
                "name": "Klaus Weber", "mapped_title": "Procurement Manager",
                "raw_title": "Einkaufsleiter", "email": "k.weber@bauck.de",
            }],
        },
    })
    raw_results = [RawSearchResult(
        title="Bauck Mühle - Kontakt", url="https://www.bauck.de",
        connector_name="tavily",
        raw_content="Bauck Mühle GmbH & Co. Einkaufsleiter: Klaus Weber. E-Mail: k.weber@bauck.de.",
    )]
    query_input = SearchQueryInput(product="Millets", country="Germany", max_results=10)

    candidates = await pipeline._extract_candidates(
        raw_results, _mock_content_fetcher(), query_input, openai_client, lambda e: None
    )

    assert len(candidates) == 1
    contact = candidates[0].contacts[0]
    assert contact.name == "Klaus Weber"
    assert contact.title == "Procurement Manager"
    assert contact.title_rank == 0
    assert contact.email == "k.weber@bauck.de"


async def test_extract_candidates_skips_ai_contact_fallback_when_regex_already_found_a_name(db: DatabaseManager):
    # The AI contact fallback must NOT run (and NOT spend budget) when the cheap regex
    # path already found a named contact - only genuine gaps should cost an AI call.
    pipeline = _make_pipeline(db)
    company_id_response = {
        "is_directory_page": False,
        "companies": [{"name": "Nordic Organic Foods AB", "website_url": None, "location": "Sweden"}],
    }
    openai_client = MagicMock()
    openai_client.chat_json.side_effect = lambda operation, *_a, **_kw: (
        company_id_response if operation == "company_identification"
        else (_ for _ in ()).throw(AssertionError("contact_identification should not have been called"))
    )
    raw_results = [RawSearchResult(
        title="Nordic Organic Foods AB - Home", url="https://www.nordicorganicfoods.se",
        connector_name="tavily",
        raw_content="Nordic Organic Foods AB. Anna Berg, Procurement Manager. info@nordicorganicfoods.se.",
    )]
    query_input = SearchQueryInput(product="Millets", country="Sweden", max_results=10)

    candidates = await pipeline._extract_candidates(
        raw_results, _mock_content_fetcher(), query_input, openai_client, lambda e: None
    )

    assert len(candidates) == 1
    assert any(c.name == "Anna Berg" for c in candidates[0].contacts)
