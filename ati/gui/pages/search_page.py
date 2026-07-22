"""Search page: product + geography selection, optional AI free-text context, a pre-run
budget/cost estimate confirmation, and the live progress panel wired to a SearchWorker
running on its own QThread so the GUI never blocks during a search.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from PySide6.QtCore import QThread
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ati.config.constants import DEFAULT_MAX_RESULTS_PER_SEARCH
from ati.core.db import DatabaseManager
from ati.core.models import SearchQueryInput
from ati.gui.widgets.geo_selector import GeoSelector
from ati.gui.widgets.product_selector import ProductSelector
from ati.gui.widgets.progress_panel import ProgressPanel
from ati.orchestration.factory import build_pipeline
from ati.orchestration.hooks import PipelineHooks
from ati.orchestration.worker import SearchWorker

logger = logging.getLogger(__name__)


class SearchPage(QWidget):
    def __init__(
        self,
        db: DatabaseManager,
        hooks: PipelineHooks,
        on_search_finished: Callable[[int], None],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._hooks = hooks
        self._on_search_finished = on_search_finished
        self._thread: QThread | None = None
        self._worker: SearchWorker | None = None

        layout = QVBoxLayout(self)
        title = QLabel("New Search")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        layout.addWidget(title)

        form_box = QGroupBox("Product && Geography")
        form_layout = QVBoxLayout(form_box)
        self._product_selector = ProductSelector()
        self._geo_selector = GeoSelector()
        form_layout.addWidget(QLabel("Product"))
        form_layout.addWidget(self._product_selector)
        form_layout.addWidget(QLabel("Target Geography"))
        form_layout.addWidget(self._geo_selector)
        layout.addWidget(form_box)

        advanced_box = QGroupBox("Advanced")
        advanced_layout = QVBoxLayout(advanced_box)
        self._free_text = QTextEdit()
        self._free_text.setPlaceholderText(
            "Optional extra context for the AI, e.g. 'premium organic buyers with 50+ employees'"
        )
        self._free_text.setFixedHeight(60)
        max_results_row = QHBoxLayout()
        max_results_row.addWidget(QLabel("Max results:"))
        self._max_results_spin = QSpinBox()
        self._max_results_spin.setRange(5, 200)
        self._max_results_spin.setValue(DEFAULT_MAX_RESULTS_PER_SEARCH)
        max_results_row.addWidget(self._max_results_spin)
        max_results_row.addStretch()
        advanced_layout.addWidget(self._free_text)
        advanced_layout.addLayout(max_results_row)
        layout.addWidget(advanced_box)

        button_row = QHBoxLayout()
        self._run_button = QPushButton("Run Search")
        self._run_button.clicked.connect(self._on_run_clicked)
        self._cancel_button = QPushButton("Cancel")
        self._cancel_button.setObjectName("SecondaryButton")
        self._cancel_button.setEnabled(False)
        self._cancel_button.clicked.connect(self._on_cancel_clicked)
        button_row.addWidget(self._run_button)
        button_row.addWidget(self._cancel_button)
        button_row.addStretch()
        layout.addLayout(button_row)

        self._progress_panel = ProgressPanel()
        layout.addWidget(self._progress_panel)
        layout.addStretch()

    def _build_query_input(self) -> SearchQueryInput:
        product, custom_product = self._product_selector.selected_product()
        country, state_region, city, worldwide = self._geo_selector.selection()
        return SearchQueryInput(
            product=product,
            custom_product=custom_product,
            country=country,
            state_region=state_region,
            city=city,
            worldwide=worldwide,
            free_text=self._free_text.toPlainText().strip(),
            max_results=self._max_results_spin.value(),
            created_by="gui",
        )

    def _on_run_clicked(self) -> None:
        query_input = self._build_query_input()
        has_product = bool(query_input.product or query_input.custom_product)
        has_geo = query_input.worldwide or bool(query_input.country)
        if not has_product or not has_geo:
            QMessageBox.warning(
                self, "Missing info",
                "Choose a product, and either a country or check Worldwide, before running a search.",
            )
            return

        pipeline = build_pipeline(self._db, self._hooks)

        estimate = asyncio.run(pipeline.estimate_cost(query_input))
        if estimate["total_estimated_usd"] > 0.02:
            reply = QMessageBox.question(
                self,
                "Confirm search cost",
                f"This search is estimated to cost about ${estimate['total_estimated_usd']:.2f} "
                f"(you have ${estimate['remaining_budget_today']:.2f} left in today's budget). Continue?",
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._run_button.setEnabled(False)
        self._cancel_button.setEnabled(True)
        self._progress_panel.start()

        self._thread = QThread()
        self._worker = SearchWorker(pipeline, query_input)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.status.connect(self._progress_panel.log_status)
        self._worker.budget_warning.connect(self._progress_panel.log_budget_warning)
        self._worker.finished.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._thread.start()

    def _on_cancel_clicked(self) -> None:
        if self._worker:
            self._worker.cancel()
            self._progress_panel.log_status("Cancelling...", "warning")

    def _on_finished(self, search_id: int, result_count: int, status: str) -> None:
        self._progress_panel.finish(result_count, status)
        self._teardown_thread()
        self._on_search_finished(search_id)

    def _on_failed(self, search_id, error: str) -> None:
        self._progress_panel.fail(error)
        self._teardown_thread()

    def _teardown_thread(self) -> None:
        self._run_button.setEnabled(True)
        self._cancel_button.setEnabled(False)
        if self._thread:
            self._thread.quit()
            self._thread.wait()
            self._thread = None
        self._worker = None
