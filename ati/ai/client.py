"""Thin wrapper around the OpenAI SDK. Every AI call in the app goes through
OpenAIClient.chat_json() so budget-gating, cost estimation/logging, and JSON-response
parsing are enforced in exactly one place.
"""

from __future__ import annotations

import json
import logging

from openai import (
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
    OpenAI,
    RateLimitError,
)
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ati.config.constants import AI_MAX_TOKENS, OPENAI_MODEL_PRICES
from ati.connectors.base import BudgetGuard
from ati.core.repository import ApiUsageRepository

logger = logging.getLogger(__name__)

# Transient OpenAI failures worth retrying with backoff: rate limits (429), timeouts,
# connection drops, and 5xx server errors. Auth/bad-request (4xx) errors are deliberately
# excluded - retrying them just wastes attempts and delays the graceful None fallback.
_RETRYABLE_OPENAI_ERRORS = (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError)


class OpenAIClient:
    def __init__(
        self,
        api_key: str | None,
        model: str,
        budget_guard: BudgetGuard,
        usage_repo: ApiUsageRepository,
        search_id: int | None = None,
    ) -> None:
        self._client = OpenAI(api_key=api_key) if api_key else None
        self.model = model
        self._budget_guard = budget_guard
        self._usage = usage_repo
        self._search_id = search_id

    def is_configured(self) -> bool:
        return self._client is not None

    def chat_json(self, operation: str, system_prompt: str, user_prompt: str) -> dict | None:
        """Call the chat completion API expecting a JSON object response.

        Returns None if unconfigured, over the shared daily budget, or the call/parse
        fails - callers must degrade gracefully (skip enrichment, keep rule-based data)
        rather than treat AI output as required.
        """
        if not self.is_configured():
            logger.warning("OpenAI client used without an API key configured (operation=%s)", operation)
            return None

        max_tokens = AI_MAX_TOKENS.get(operation, 400)
        estimated_cost = self._estimate_cost(len(system_prompt) + len(user_prompt), max_tokens)
        # Reserve the estimated cost for the duration of the (possibly retried) call so
        # concurrent AI calls can't each pass the budget check before any records spend.
        with self._budget_guard.reserve(estimated_cost) as granted:
            if not granted:
                logger.info("Daily budget exhausted; skipping OpenAI call for operation=%s", operation)
                return None

            try:
                response = self._create_with_retry(system_prompt, user_prompt, max_tokens)
            except Exception as exc:
                logger.error("OpenAI call failed for operation=%s: %s", operation, exc)
                self._usage.log(
                    "openai", operation, cost_estimate=0.0, success=False,
                    error_message=str(exc), search_id=self._search_id,
                )
                return None

            usage = response.usage
            tokens_in = usage.prompt_tokens if usage else 0
            tokens_out = usage.completion_tokens if usage else 0
            self._usage.log(
                "openai", operation, tokens_in=tokens_in, tokens_out=tokens_out,
                cost_estimate=self._actual_cost(tokens_in, tokens_out), success=True,
                search_id=self._search_id,
            )

            content = response.choices[0].message.content if response.choices else None
            if not content:
                return None
            try:
                return json.loads(content)
            except json.JSONDecodeError:
                logger.error("OpenAI returned non-JSON content for operation=%s", operation)
                return None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=1, max=10),
        retry=retry_if_exception_type(_RETRYABLE_OPENAI_ERRORS),
        reraise=True,
    )
    def _create_with_retry(self, system_prompt: str, user_prompt: str, max_tokens: int):
        """The actual chat-completion call, retried up to 3 times with exponential backoff
        on transient errors (429/timeout/5xx). Non-retryable errors and a final exhausted
        retry both propagate to chat_json's except-block, which logs and returns None."""
        return self._client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
            temperature=0.2,
        )

    def _price(self) -> dict[str, float]:
        return OPENAI_MODEL_PRICES.get(self.model, OPENAI_MODEL_PRICES["gpt-4o-mini"])

    def _estimate_cost(self, prompt_chars: int, max_output_tokens: int) -> float:
        # ~4 chars/token heuristic for a pre-call estimate; actual spend is logged from real usage after the call.
        price = self._price()
        estimated_input_tokens = prompt_chars / 4
        return (estimated_input_tokens / 1_000_000) * price["input"] + (
            max_output_tokens / 1_000_000
        ) * price["output"]

    def _actual_cost(self, tokens_in: int, tokens_out: int) -> float:
        price = self._price()
        return (tokens_in / 1_000_000) * price["input"] + (tokens_out / 1_000_000) * price["output"]
