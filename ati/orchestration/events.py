"""Progress events emitted by SearchPipeline as it runs. Both front-ends consume the same
event shapes: the Qt worker (ati.orchestration.worker) translates them into Qt signals, and
the Telegram bot (ati.telegram_bot.notifier) translates them into chat messages. Keeping
the event shape front-end-agnostic is what lets one pipeline drive both.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Union


@dataclass
class StatusMessage:
    text: str
    level: Literal["info", "warning", "error"] = "info"


@dataclass
class ResultBatch:
    company_ids: list[int]


@dataclass
class BudgetWarning:
    spent_today: float
    daily_budget: float


@dataclass
class SearchFinished:
    search_id: int
    result_count: int
    status: str  # completed / cancelled


@dataclass
class SearchFailed:
    search_id: int | None
    error: str


ProgressEvent = Union[StatusMessage, ResultBatch, BudgetWarning, SearchFinished, SearchFailed]
