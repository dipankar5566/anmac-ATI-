"""Unit tests for query expansion parsing/fallback logic. OpenAIClient is mocked here, so
these test only ati.ai.query_expander - not real API calls.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from ati.ai.cache import AiCache
from ati.ai.query_expander import expand_query
from ati.core.db import DatabaseManager
from ati.core.models import SearchQueryInput


def _mock_client(return_value):
    client = MagicMock()
    client.chat_json.return_value = return_value
    return client


def test_expand_query_parses_valid_response(db: DatabaseManager):
    client = _mock_client({
        "search_queries": ["organic millet importer sweden", "organic food distributor sweden"],
        "target_company_types": ["organic food distributor", "health food retailer"],
        "industry_filters": ["organic", "millet"],
    })
    query_input = SearchQueryInput(product="Millets", country="Sweden", free_text="organic")
    result = expand_query(query_input, client, AiCache(db))

    assert len(result.search_queries) == 2
    assert "organic food distributor" in result.target_company_types
    assert "millet" in result.industry_filters


def test_expand_query_falls_back_gracefully_when_ai_unavailable(db: DatabaseManager):
    client = _mock_client(None)
    query_input = SearchQueryInput(product="Rice", country="Germany")
    result = expand_query(query_input, client, AiCache(db))

    assert len(result.search_queries) >= 1
    assert "importer" in result.target_company_types


def test_expand_query_falls_back_on_malformed_response_missing_key(db: DatabaseManager):
    client = _mock_client({"target_company_types": ["importer"]})  # no "search_queries" key
    query_input = SearchQueryInput(product="Saffron", worldwide=True)
    result = expand_query(query_input, client, AiCache(db))

    assert len(result.search_queries) >= 1  # fallback engaged, doesn't crash the pipeline


def test_expand_query_caches_and_skips_second_ai_call(db: DatabaseManager):
    client = _mock_client({
        "search_queries": ["q1"], "target_company_types": ["importer"], "industry_filters": ["rice"],
    })
    cache = AiCache(db)
    query_input = SearchQueryInput(product="Rice", country="Germany")

    first = expand_query(query_input, client, cache)
    second = expand_query(query_input, client, cache)

    assert client.chat_json.call_count == 1
    assert first.search_queries == second.search_queries


def test_expand_query_worldwide_label_used_in_original_input(db: DatabaseManager):
    client = _mock_client(None)
    query_input = SearchQueryInput(product="Rice", worldwide=True)
    result = expand_query(query_input, client, AiCache(db))
    assert "Worldwide" in result.original_input
