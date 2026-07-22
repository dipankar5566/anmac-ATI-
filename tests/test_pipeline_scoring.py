"""Unit tests for the search pipeline's scoring/persistence stage
(SearchPipeline._score_persist_and_summarize), focused on the second-pass
buyer-plausibility validation: companies the AI summary call flags as not a plausible
buyer (an individual person, an unrelated business, a competing Indian exporter) must be
excluded from persisted results, while a missing/unavailable AI response must fail open
(never silently drop a lead just because the AI call didn't return anything).
"""

from __future__ import annotations

from unittest.mock import MagicMock

from ati.config.settings import AppSettings
from ati.connectors.base import BudgetGuard
from ati.core.db import DatabaseManager
from ati.core.models import Company, ExpandedQuery, SearchRecord, SearchQueryInput
from ati.core.repository import ApiUsageRepository, CompanyRepository, SearchRepository
from ati.orchestration.search_pipeline import SearchPipeline


def _make_pipeline(db: DatabaseManager) -> SearchPipeline:
    settings = AppSettings()
    budget_guard = BudgetGuard(ApiUsageRepository(db), daily_budget_usd=100.0)
    return SearchPipeline(
        db=db, settings=settings, openai_api_key=None, tavily_api_key=None,
        google_places_api_key=None, budget_guard=budget_guard,
    )


def _make_search_id(db: DatabaseManager) -> int:
    return SearchRepository(db).create(SearchRecord(product="Millets", country="Germany"))


def _mock_openai_client(chat_json_return):
    client = MagicMock()
    client.chat_json.return_value = chat_json_return
    client.model = "gpt-4o-mini"  # summarize_company logs this into ai_cache; must be a real string, not a MagicMock
    return client


async def test_score_persist_excludes_company_flagged_as_not_plausible_buyer(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    search_id = _make_search_id(db)
    openai_client = _mock_openai_client({
        "is_plausible_buyer": False,
        "short_summary": "This is actually a personal contact-lookup profile, not a company.",
        "business_type": "", "what_they_import": "", "why_buy_from_india": "",
        "risk_level": "unknown", "opportunity_level": "unknown",
    })
    company = Company(name="Juan Carlos Linde", normalized_name="juan carlos linde", combined_text="profile page text")
    query_input = SearchQueryInput(product="Millets", country="Germany")

    persisted_ids = await pipeline._score_persist_and_summarize(
        [company], search_id, query_input, ExpandedQuery(original_input=""), openai_client, lambda e: None
    )

    assert persisted_ids == []
    assert CompanyRepository(db).list_leads(limit=10) == []


async def test_score_persist_keeps_company_flagged_as_plausible_buyer(db: DatabaseManager):
    pipeline = _make_pipeline(db)
    search_id = _make_search_id(db)
    openai_client = _mock_openai_client({
        "is_plausible_buyer": True,
        "short_summary": "A real organic food distributor.",
        "business_type": "distributor", "what_they_import": "grains",
        "why_buy_from_india": "growing demand", "risk_level": "low", "opportunity_level": "high",
    })
    company = Company(name="Nordic Organic Foods AB", normalized_name="nordic organic foods ab", combined_text="a real company page")
    query_input = SearchQueryInput(product="Millets", country="Sweden")

    persisted_ids = await pipeline._score_persist_and_summarize(
        [company], search_id, query_input, ExpandedQuery(original_input=""), openai_client, lambda e: None
    )

    assert len(persisted_ids) == 1
    saved = CompanyRepository(db).get_by_id(persisted_ids[0])
    assert saved.name == "Nordic Organic Foods AB"
    assert saved.ai_summary_data.is_plausible_buyer is True


async def test_score_persist_fails_open_when_ai_summary_unavailable(db: DatabaseManager):
    # AI down/over budget -> summarize_company() returns None entirely - must NOT be
    # treated as "not a plausible buyer"; the lead is kept with no AI summary attached.
    pipeline = _make_pipeline(db)
    search_id = _make_search_id(db)
    openai_client = _mock_openai_client(None)
    company = Company(name="Some Company", normalized_name="some company", combined_text="page text")
    query_input = SearchQueryInput(product="Millets", country="Germany")

    persisted_ids = await pipeline._score_persist_and_summarize(
        [company], search_id, query_input, ExpandedQuery(original_input=""), openai_client, lambda e: None
    )

    assert len(persisted_ids) == 1
    saved = CompanyRepository(db).get_by_id(persisted_ids[0])
    assert saved.ai_summary_data is None
