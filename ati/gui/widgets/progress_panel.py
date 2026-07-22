"""Progress bar + live scrolling log, wired to a SearchWorker's Qt signals from the Search page."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QPlainTextEdit, QProgressBar, QVBoxLayout, QWidget

_LEVEL_PREFIX = {"info": "", "warning": "[WARN] ", "error": "[ERROR] "}


class ProgressPanel(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._status_label = QLabel("Idle")
        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 0)  # indeterminate - the pipeline doesn't expose a % complete
        self._progress_bar.setVisible(False)

        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumBlockCount(500)
        self._log.setFixedHeight(160)

        layout.addWidget(self._status_label)
        layout.addWidget(self._progress_bar)
        layout.addWidget(self._log)

    def start(self) -> None:
        self._log.clear()
        self._progress_bar.setVisible(True)
        self._status_label.setText("Running...")

    def log_status(self, text: str, level: str = "info") -> None:
        self._log.appendPlainText(f"{_LEVEL_PREFIX.get(level, '')}{text}")
        self._status_label.setText(text)

    def log_budget_warning(self, spent: float, budget: float) -> None:
        self._log.appendPlainText(f"[BUDGET] ${spent:.2f} of ${budget:.2f} daily budget used")

    def finish(self, result_count: int, status: str) -> None:
        self._progress_bar.setVisible(False)
        self._status_label.setText(f"{status.capitalize()} - {result_count} leads found")

    def fail(self, error: str) -> None:
        self._progress_bar.setVisible(False)
        self._status_label.setText("Failed")
        self._log.appendPlainText(f"[ERROR] {error}")
