"""Unit tests for AI-assisted contact identification (ati.ai.contact_extractor).
OpenAIClient is mocked, so these test only the parsing/caching/fallback logic - not real
API calls.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from ati.ai.cache import AiCache
from ati.ai.contact_extractor import identify_contacts
from ati.core.db import DatabaseManager


def _mock_client(return_value):
    client = MagicMock()
    client.chat_json.return_value = return_value
    return client


def test_identify_contacts_parses_mapped_title(db: DatabaseManager):
    client = _mock_client({
        "contacts": [{
            "name": "Klaus Weber", "mapped_title": "Procurement Manager",
            "raw_title": "Einkaufsleiter", "email": "k.weber@example.de",
        }],
    })
    contacts = identify_contacts("Einkaufsleiter: Klaus Weber, k.weber@example.de", client, AiCache(db))

    assert len(contacts) == 1
    assert contacts[0].name == "Klaus Weber"
    assert contacts[0].mapped_title == "Procurement Manager"
    assert contacts[0].raw_title == "Einkaufsleiter"
    assert contacts[0].email == "k.weber@example.de"


def test_identify_contacts_returns_empty_list_when_ai_unavailable(db: DatabaseManager):
    client = _mock_client(None)
    contacts = identify_contacts("some page text", client, AiCache(db))
    assert contacts == []


def test_identify_contacts_returns_empty_list_for_empty_text(db: DatabaseManager):
    client = _mock_client({"contacts": [{"name": "Should not be called"}]})
    contacts = identify_contacts("   ", client, AiCache(db))
    assert contacts == []
    client.chat_json.assert_not_called()


def test_identify_contacts_skips_entries_without_a_name(db: DatabaseManager):
    client = _mock_client({"contacts": [{"name": ""}, {"name": "Real Person", "mapped_title": None}]})
    contacts = identify_contacts("text", client, AiCache(db))
    assert len(contacts) == 1
    assert contacts[0].name == "Real Person"
    assert contacts[0].mapped_title is None


def test_identify_contacts_caches_and_skips_second_ai_call(db: DatabaseManager):
    client = _mock_client({"contacts": [{"name": "Klaus Weber", "mapped_title": "Procurement Manager"}]})
    cache = AiCache(db)
    identify_contacts("same page text", client, cache)
    identify_contacts("same page text", client, cache)
    assert client.chat_json.call_count == 1
