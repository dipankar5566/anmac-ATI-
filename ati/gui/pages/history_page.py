"""Search history page: past searches (GUI- or Telegram-triggered), reopen into Results,
per-search notes, and delete (the search record only - companies it found are kept)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ati.core.models import Company
from ati.core.repository import CompanyRepository, SearchRepository

_SEARCH_ID_ROLE = 1000


class HistoryPage(QWidget):
    def __init__(
        self,
        search_repo: SearchRepository,
        company_repo: CompanyRepository,
        on_reopen: Callable[[list[Company]], None],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._search_repo = search_repo
        self._company_repo = company_repo
        self._on_reopen = on_reopen

        outer = QVBoxLayout(self)
        title = QLabel("Search History")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        outer.addWidget(title)

        body = QHBoxLayout()
        self._list = QListWidget()
        self._list.currentItemChanged.connect(self._on_select)
        body.addWidget(self._list, 2)

        detail_col = QVBoxLayout()
        detail_col.addWidget(QLabel("Notes"))
        self._notes_edit = QTextEdit()
        self._notes_edit.setPlaceholderText("Notes for this search...")
        detail_col.addWidget(self._notes_edit)

        button_row = QHBoxLayout()
        reopen_button = QPushButton("Reopen in Results")
        reopen_button.clicked.connect(self._reopen)
        save_notes_button = QPushButton("Save Notes")
        save_notes_button.setObjectName("SecondaryButton")
        save_notes_button.clicked.connect(self._save_notes)
        delete_button = QPushButton("Delete")
        delete_button.setObjectName("DangerButton")
        delete_button.clicked.connect(self._delete)
        button_row.addWidget(reopen_button)
        button_row.addWidget(save_notes_button)
        button_row.addWidget(delete_button)
        detail_col.addLayout(button_row)
        body.addLayout(detail_col, 1)

        outer.addLayout(body)
        self.refresh()

    def refresh(self) -> None:
        self._list.clear()
        for search in self._search_repo.list_recent(limit=100):
            geo = "Worldwide" if search.worldwide else (search.country or "Any location")
            product = search.custom_product or search.product or "Custom"
            source = "Telegram" if search.created_by == "telegram" else "Desktop"
            label = f"#{search.id} - {product} - {geo} [{source}] ({search.status}, {search.result_count} leads)"
            item = QListWidgetItem(label)
            item.setData(_SEARCH_ID_ROLE, search.id)
            self._list.addItem(item)

    def _current_search_id(self) -> int | None:
        item = self._list.currentItem()
        return item.data(_SEARCH_ID_ROLE) if item else None

    def _on_select(self, current: QListWidgetItem, previous: QListWidgetItem) -> None:
        search_id = current.data(_SEARCH_ID_ROLE) if current else None
        if search_id is None:
            self._notes_edit.clear()
            return
        search = self._search_repo.get(search_id)
        self._notes_edit.setPlainText((search.notes or "") if search else "")

    def _save_notes(self) -> None:
        search_id = self._current_search_id()
        if search_id is not None:
            self._search_repo.update_notes(search_id, self._notes_edit.toPlainText())
            QMessageBox.information(self, "Saved", "Notes saved.")

    def _reopen(self) -> None:
        search_id = self._current_search_id()
        if search_id is not None:
            companies = self._search_repo.list_result_companies(search_id, self._company_repo)
            self._on_reopen(companies)

    def _delete(self) -> None:
        search_id = self._current_search_id()
        if search_id is None:
            return
        reply = QMessageBox.question(
            self, "Delete search", "Delete this search record? The companies it found are kept."
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._search_repo.delete(search_id)
            self.refresh()
