"""OpenAIClient.chat_json reliability: retry/backoff on transient errors, fail-fast on
non-retryable ones, budget gating, and graceful None fallback. The OpenAI SDK is mocked -
no real API calls."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from openai import BadRequestError, RateLimitError

from ati.ai.client import OpenAIClient


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch):
    # tenacity's exponential backoff sleeps via time.sleep; neutralize it so the retry
    # tests run instantly instead of waiting real seconds.
    monkeypatch.setattr("time.sleep", lambda *_a, **_k: None)


def _grant_all_budget():
    guard = MagicMock()
    guard.reserve.return_value.__enter__.return_value = True
    guard.reserve.return_value.__exit__.return_value = False
    return guard


def _ok_response():
    response = MagicMock()
    response.usage.prompt_tokens = 100
    response.usage.completion_tokens = 20
    response.choices[0].message.content = '{"ok": true}'
    return response


def _make_client(create_side_effect):
    client = OpenAIClient(
        api_key="sk-test", model="gpt-4o-mini",
        budget_guard=_grant_all_budget(), usage_repo=MagicMock(),
    )
    client._client = MagicMock()
    client._client.chat.completions.create.side_effect = create_side_effect
    return client


def _rate_limit_error() -> RateLimitError:
    # Construct without hitting the SDK's arg-heavy __init__; only its type matters to retry.
    return RateLimitError.__new__(RateLimitError)


def test_chat_json_retries_transient_error_then_succeeds():
    client = _make_client([_rate_limit_error(), _rate_limit_error(), _ok_response()])
    result = client.chat_json("summary", "system", "user")
    assert result == {"ok": True}
    assert client._client.chat.completions.create.call_count == 3


def test_chat_json_gives_up_after_exhausting_retries():
    client = _make_client([_rate_limit_error(), _rate_limit_error(), _rate_limit_error()])
    result = client.chat_json("summary", "system", "user")
    assert result is None  # graceful degradation, not a raised exception
    assert client._client.chat.completions.create.call_count == 3  # capped at 3 attempts


def test_chat_json_does_not_retry_non_transient_error():
    client = _make_client(BadRequestError.__new__(BadRequestError))
    result = client.chat_json("summary", "system", "user")
    assert result is None
    assert client._client.chat.completions.create.call_count == 1  # no wasted retries on a 4xx


def test_chat_json_skips_call_when_budget_denied():
    guard = MagicMock()
    guard.reserve.return_value.__enter__.return_value = False  # reservation refused
    guard.reserve.return_value.__exit__.return_value = False
    client = OpenAIClient("sk-test", "gpt-4o-mini", guard, MagicMock())
    client._client = MagicMock()
    assert client.chat_json("summary", "system", "user") is None
    client._client.chat.completions.create.assert_not_called()
