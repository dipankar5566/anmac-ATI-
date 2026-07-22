"""Bridges SearchPipeline (pure asyncio) onto a Qt background thread. SearchWorker is a
QObject moved to a QThread by its owner (ati.gui.pages.search_page); its run() slot spins
up a fresh asyncio event loop and drives the pipeline, translating each ProgressEvent into
a Qt signal. Cross-thread signal emission is automatically queued by Qt (the default
Qt.QueuedConnection for connections whose receiver lives on a different thread), so the
GUI never blocks and no manual locking is required on the receiving side.
"""

from __future__ import annotations

import asyncio
import logging

from PySide6.QtCore import QObject, Signal

from ati.core.models import SearchQueryInput
from ati.orchestration.events import BudgetWarning, ResultBatch, SearchFailed, SearchFinished, StatusMessage
from ati.orchestration.search_pipeline import SearchPipeline

logger = logging.getLogger(__name__)


class SearchWorker(QObject):
    status = Signal(str, str)            # text, level
    results_batch_ready = Signal(list)   # list[int] of company ids
    budget_warning = Signal(float, float)  # spent_today, daily_budget
    finished = Signal(int, int, str)     # search_id, result_count, status
    failed = Signal(object, str)         # search_id (int|None), error

    def __init__(self, pipeline: SearchPipeline, query_input: SearchQueryInput) -> None:
        super().__init__()
        self._pipeline = pipeline
        self._query_input = query_input

    def _emit(self, event) -> None:
        if isinstance(event, StatusMessage):
            self.status.emit(event.text, event.level)
        elif isinstance(event, ResultBatch):
            self.results_batch_ready.emit(event.company_ids)
        elif isinstance(event, BudgetWarning):
            self.budget_warning.emit(event.spent_today, event.daily_budget)
        elif isinstance(event, SearchFinished):
            self.finished.emit(event.search_id, event.result_count, event.status)
        elif isinstance(event, SearchFailed):
            self.failed.emit(event.search_id, event.error)

    def run(self) -> None:
        """Slot: call after moving this object to its QThread (thread.started.connect(worker.run))."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._pipeline.run(self._query_input, self._emit))
        except Exception as exc:  # pragma: no cover - defensive; pipeline.run() already guards internally
            logger.exception("Search worker thread crashed")
            self.failed.emit(None, str(exc))
        finally:
            loop.close()

    def cancel(self) -> None:
        self._pipeline.cancel()
