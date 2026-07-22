"""Decision-maker ranking is primarily rule-based (see ati.core.extraction.DecisionMakerMatcher
matching free text against config.constants.TITLE_RANK). This module adds an OPTIONAL,
off-by-default AI tie-break for ambiguous or non-English titles the rule-based matcher
couldn't rank, batching every unranked contact from a company into a single prompt to
minimize call count. Toggled via AppSettings.ai_decision_rank_enabled.
"""

from __future__ import annotations

from ati.ai.client import OpenAIClient
from ati.ai.prompts import DECISION_RANK_SYSTEM, build_decision_rank_prompt


def rank_ambiguous_contacts(contacts: list[tuple[str, str]], client: OpenAIClient) -> list[str]:
    """Given (name, raw_title) pairs the rule-based matcher couldn't rank, return names
    ordered most-likely-decision-maker-first. Falls back to input order if the AI call is
    unavailable/over budget - this is a best-effort tie-break, never a hard requirement."""
    if not contacts:
        return []

    result = client.chat_json("decision_rank", DECISION_RANK_SYSTEM, build_decision_rank_prompt(contacts))
    original_order = [name for name, _ in contacts]
    if not result or not result.get("ranked_names"):
        return original_order

    known_names = set(original_order)
    ranked = [name for name in result["ranked_names"] if name in known_names]
    # Append any names the model dropped, preserving original order, so nobody is lost.
    ranked += [name for name in original_order if name not in ranked]
    return ranked
