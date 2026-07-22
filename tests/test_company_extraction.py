"""Unit tests for AI-assisted company identification (ati.ai.company_extractor).
OpenAIClient is mocked, so these test only the parsing/caching/fallback logic - not real
API calls.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from ati.ai.cache import AiCache
from ati.ai.company_extractor import identify_companies
from ati.core.db import DatabaseManager


def _mock_client(return_value):
    client = MagicMock()
    client.chat_json.return_value = return_value
    return client


def test_identify_companies_single_site_returns_one_mention(db: DatabaseManager):
    client = _mock_client({
        "is_directory_page": False,
        "companies": [{"name": "Nordic Organic Foods AB", "website_url": None, "location": "Sweden"}],
    })
    mentions = identify_companies(
        "https://www.nordicorganicfoods.se", "Nordic Organic Foods AB is an importer...",
        client, AiCache(db),
    )
    assert len(mentions) == 1
    assert mentions[0].name == "Nordic Organic Foods AB"
    assert mentions[0].from_directory_page is False


def test_identify_companies_directory_page_returns_multiple_mentions(db: DatabaseManager):
    client = _mock_client({
        "is_directory_page": True,
        "companies": [
            {"name": "Baltic Imports", "website_url": "balticimports.com", "location": "Latvia"},
            {"name": "Nordic Trading Co", "website_url": None, "location": "Sweden"},
        ],
    })
    mentions = identify_companies(
        "https://usetorg.com/buyers/millet", "A directory listing many buyers...",
        client, AiCache(db),
    )
    assert len(mentions) == 2
    assert all(m.from_directory_page for m in mentions)
    names = {m.name for m in mentions}
    assert names == {"Baltic Imports", "Nordic Trading Co"}


def test_identify_companies_returns_empty_list_when_ai_unavailable(db: DatabaseManager):
    client = _mock_client(None)
    mentions = identify_companies("https://example.com", "some page text", client, AiCache(db))
    assert mentions == []


def test_identify_companies_returns_empty_list_for_empty_text(db: DatabaseManager):
    client = _mock_client({"companies": [{"name": "Should not be called"}]})
    mentions = identify_companies("https://example.com", "   ", client, AiCache(db))
    assert mentions == []
    client.chat_json.assert_not_called()


def test_identify_companies_skips_entries_without_a_name(db: DatabaseManager):
    client = _mock_client({
        "is_directory_page": True,
        "companies": [{"name": ""}, {"name": "Real Company"}],
    })
    mentions = identify_companies("https://example.com", "text", client, AiCache(db))
    assert len(mentions) == 1
    assert mentions[0].name == "Real Company"


def test_identify_companies_caches_and_skips_second_ai_call(db: DatabaseManager):
    client = _mock_client({
        "is_directory_page": False,
        "companies": [{"name": "Nordic Organic Foods AB"}],
    })
    cache = AiCache(db)
    identify_companies("https://example.com", "same page text", client, cache)
    identify_companies("https://example.com", "same page text", client, cache)
    assert client.chat_json.call_count == 1
