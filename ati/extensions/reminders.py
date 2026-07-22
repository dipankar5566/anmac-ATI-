"""Calendar / follow-up reminders extension - the "Calendar / follow-up reminders" candidate
module from ati/extensions/README.md. Unlike ati.extensions.crm's single follow_up_date per
pipeline stage, this is a general-purpose reminder list: a lead can have several reminders
over time, and reminders aren't limited to leads already in the CRM pipeline.

Wiring:
  - on_register() creates lead_reminders if it doesn't exist yet (idempotent, like
    CrmRepository.ensure_schema()), attaches to HOOK_POST_PERSIST so a company scoring
    at/above a configurable threshold gets an auto-suggested follow-up reminder the moment
    it's saved, and adds a "Reminders" sidebar page.
  - README.md describes this as attaching via post_scoring, but post_scoring/post_summary
    fire before persistence (company.id is None there - see ati/orchestration/hooks.py and
    CLAUDE.md). post_persist is the documented hook for anything needing a real foreign key,
    exactly what ati.extensions.crm already uses for its own auto-add - this module follows
    that precedent instead of the README's imprecise wording.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from typing import TYPE_CHECKING

from ati.core.db import DatabaseManager
from ati.core.models import Company, utc_now_iso
from ati.core.repository import CompanyRepository, SettingsRepository
from ati.extensions.base import AppContext, ExtensionModule
from ati.orchestration.hooks import HOOK_POST_PERSIST

if TYPE_CHECKING:
    # Local (not module-level) import at the actual call site in on_register() below -
    # ati.extensions.crm imports ReminderRepository from this module the same way, and a
    # top-level cross-import both directions would be a real circular import at Python
    # module-load time. Deferring to a function-scoped import breaks the cycle: by the time
    # on_register() actually runs (after ExtensionRegistry has finished importing *this*
    # module), importing the other module - whether or not it's been loaded yet - is no
    # longer circular, since neither module's own top-level code needs the other.
    from ati.extensions.crm import CrmRepository

logger = logging.getLogger(__name__)

_SETTING_AUTO_SUGGEST_ENABLED = "reminder_auto_suggest_enabled"
_SETTING_AUTO_SUGGEST_THRESHOLD = "reminder_auto_suggest_threshold"
_SETTING_AUTO_SUGGEST_DAYS_AHEAD = "reminder_auto_suggest_days_ahead"
_DEFAULT_AUTO_SUGGEST_ENABLED = True
_DEFAULT_AUTO_SUGGEST_THRESHOLD = 70.0
_DEFAULT_AUTO_SUGGEST_DAYS_AHEAD = 7
_AUTO_SUGGEST_NOTE = "Follow up on new high-score lead"


# ----------------------------------------------------------------------------------------
# Data + persistence
# ----------------------------------------------------------------------------------------


@dataclass
class Reminder:
    id: int | None
    company_id: int
    due_date: str  # ISO date (YYYY-MM-DD), no time component
    note: str = ""
    completed: bool = False
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    # Populated only by list_all()'s join against companies - not part of lead_reminders itself.
    company_name: str = ""
    country: str | None = None
    lead_score: float = 0.0


class ReminderRepository:
    """Owns the lead_reminders table end to end. Unlike CrmRepository/EmailDraftRepository
    (UNIQUE company_id, one record per company), company_id here is NOT unique - a lead can
    have several reminders over time, so add() always inserts a new row rather than
    upserting. ON DELETE CASCADE still applies: deleting a lead from the core Leads page
    removes all of its reminders too, no extension-side cleanup needed."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def ensure_schema(self) -> None:
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS lead_reminders (
                 id          INTEGER PRIMARY KEY AUTOINCREMENT,
                 company_id  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                 due_date    TEXT NOT NULL,
                 note        TEXT NOT NULL DEFAULT '',
                 completed   INTEGER NOT NULL DEFAULT 0,
                 created_at  TEXT NOT NULL,
                 updated_at  TEXT NOT NULL
               )"""
        )
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_lead_reminders_company ON lead_reminders(company_id)")

    @staticmethod
    def _row_to_record(row) -> Reminder:
        return Reminder(
            id=row["id"],
            company_id=row["company_id"],
            due_date=row["due_date"],
            note=row["note"] or "",
            completed=bool(row["completed"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            company_name=row["name"] if "name" in row.keys() else "",
            country=row["country"] if "country" in row.keys() else None,
            lead_score=row["lead_score"] if "lead_score" in row.keys() else 0.0,
        )

    def get_by_id(self, reminder_id: int) -> Reminder | None:
        row = self._db.query_one("SELECT * FROM lead_reminders WHERE id = ?", (reminder_id,))
        return self._row_to_record(row) if row else None

    def add(self, company_id: int, due_date: str, note: str = "") -> Reminder:
        now = utc_now_iso()
        cur = self._db.execute(
            "INSERT INTO lead_reminders (company_id, due_date, note, completed, created_at, updated_at) "
            "VALUES (?, ?, ?, 0, ?, ?)",
            (company_id, due_date, note, now, now),
        )
        return Reminder(
            id=cur.lastrowid, company_id=company_id, due_date=due_date, note=note,
            completed=False, created_at=now, updated_at=now,
        )

    def update(
        self, reminder_id: int, *, due_date: str | None = None,
        note: str | None = None, completed: bool | None = None,
    ) -> None:
        """Partial update - only fields explicitly passed are changed (None means unchanged;
        unlike CrmRepository.update's follow_up_date, there's no "clear to None" case here
        since a reminder always has a due_date and completed is a plain bool)."""
        record = self.get_by_id(reminder_id)
        if record is None:
            return
        new_due = due_date if due_date is not None else record.due_date
        new_note = note if note is not None else record.note
        new_completed = record.completed if completed is None else completed
        self._db.execute(
            "UPDATE lead_reminders SET due_date = ?, note = ?, completed = ?, updated_at = ? WHERE id = ?",
            (new_due, new_note, 1 if new_completed else 0, utc_now_iso(), reminder_id),
        )

    def remove(self, reminder_id: int) -> None:
        self._db.execute("DELETE FROM lead_reminders WHERE id = ?", (reminder_id,))

    def has_pending_for_company(self, company_id: int) -> bool:
        row = self._db.query_one(
            "SELECT 1 FROM lead_reminders WHERE company_id = ? AND completed = 0 LIMIT 1", (company_id,)
        )
        return row is not None

    def get_earliest_pending(self, company_id: int) -> Reminder | None:
        """The soonest-due pending reminder for a company, or None if it has none - this is
        what ati.extensions.crm.PipelinePage's "Follow-up date" field is a live view onto,
        instead of crm_pipeline owning a separate, unsynced follow_up_date of its own."""
        row = self._db.query_one(
            "SELECT * FROM lead_reminders WHERE company_id = ? AND completed = 0 "
            "ORDER BY due_date ASC, updated_at DESC LIMIT 1",
            (company_id,),
        )
        return self._row_to_record(row) if row else None

    def set_or_create_earliest(self, company_id: int, due_date: str | None, default_note: str = "") -> None:
        """Used by ati.extensions.crm's Pipeline follow-up field, which edits "the earliest
        pending reminder" rather than owning a separate date of its own:
        - due_date=None: mark the earliest pending reminder completed (if any) - preserves
          it/its note as history instead of deleting, no-op if there isn't one.
        - due_date given: update the earliest pending reminder's due_date in place if one
          exists (its existing note is left untouched - don't clobber a user's own note with
          a generic default), otherwise create a new reminder with default_note.
        """
        existing = self.get_earliest_pending(company_id)
        if due_date is None:
            if existing is not None:
                self.update(existing.id, completed=True)
            return
        if existing is not None:
            self.update(existing.id, due_date=due_date)
        else:
            self.add(company_id, due_date, default_note)

    def list_all(self, *, include_completed: bool = False) -> list[Reminder]:
        where = "" if include_completed else "WHERE r.completed = 0"
        rows = self._db.query(
            f"SELECT r.*, c.name, c.country, c.lead_score FROM lead_reminders r "
            f"JOIN companies c ON c.id = r.company_id {where} "
            f"ORDER BY r.completed ASC, r.due_date ASC, r.updated_at DESC"
        )
        return [self._row_to_record(r) for r in rows]


# ----------------------------------------------------------------------------------------
# Extension registration
# ----------------------------------------------------------------------------------------


class ReminderExtension(ExtensionModule):
    name = "reminders"
    version = "0.1.0"

    def on_register(self, context: AppContext) -> None:
        self._repo = ReminderRepository(context.db)
        self._repo.ensure_schema()
        self._settings_repo = SettingsRepository(context.db)
        self._company_repo = CompanyRepository(context.db)

        # Cross-extension: ati.extensions.crm's Pipeline page reads/writes reminders (its
        # follow-up field is a view onto get_earliest_pending()/set_or_create_earliest()),
        # and this page shows each lead's CRM stage. Neither extension's on_register() order
        # is guaranteed (ExtensionRegistry discovers via pkgutil), so each side also builds
        # and ensure_schema()'s the OTHER's repository itself - both ensure_schema() calls
        # are idempotent CREATE TABLE IF NOT EXISTS, so this is safe and order-independent.
        from ati.extensions.crm import CrmRepository

        self._crm_repo = CrmRepository(context.db)
        self._crm_repo.ensure_schema()

        context.register_pipeline_hook(HOOK_POST_PERSIST, self._on_post_persist)
        context.register_sidebar_page("Reminders", self._build_page)

    def _on_post_persist(self, company: Company) -> None:
        if company.id is None:
            return
        enabled = self._settings_repo.get(_SETTING_AUTO_SUGGEST_ENABLED, _DEFAULT_AUTO_SUGGEST_ENABLED)
        if not enabled:
            return
        threshold = self._settings_repo.get(_SETTING_AUTO_SUGGEST_THRESHOLD, _DEFAULT_AUTO_SUGGEST_THRESHOLD)
        if company.lead_score < threshold:
            return
        # Avoid spamming a duplicate reminder every time an already-flagged lead resurfaces
        # in a later search - only suggest one if there isn't already a pending reminder.
        if self._repo.has_pending_for_company(company.id):
            return
        days_ahead = self._settings_repo.get(_SETTING_AUTO_SUGGEST_DAYS_AHEAD, _DEFAULT_AUTO_SUGGEST_DAYS_AHEAD)
        due_date = (datetime.now(timezone.utc) + timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        self._repo.add(company.id, due_date, _AUTO_SUGGEST_NOTE)

    def _build_page(self) -> QWidget:
        return ReminderPage(self._repo, self._company_repo, self._settings_repo, self._crm_repo)

    def get_extension_points(self) -> dict[str, str]:
        return {
            HOOK_POST_PERSIST: "Auto-suggests a follow-up reminder for companies scoring "
            "at/above the configured threshold"
        }


# ----------------------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------------------

_COLUMNS = ["Company", "Country", "Score", "Stage", "Due Date", "Note", "Status"]
_REMINDER_ID_ROLE = Qt.ItemDataRole.UserRole
_COMPANY_ID_ROLE = Qt.ItemDataRole.UserRole


class ReminderPage(QWidget):
    def __init__(
        self, repo: ReminderRepository, company_repo: CompanyRepository,
        settings_repo: SettingsRepository, crm_repo: "CrmRepository", parent=None,
    ) -> None:
        super().__init__(parent)
        self._repo = repo
        self._company_repo = company_repo
        self._settings_repo = settings_repo
        self._crm_repo = crm_repo
        self._selected_reminder: Reminder | None = None
        self._selected_reminder_id: int | None = None
        self._pending_company: Company | None = None

        outer = QVBoxLayout(self)
        title = QLabel("Reminders")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        outer.addWidget(title)

        outer.addLayout(self._build_auto_suggest_row())
        outer.addLayout(self._build_search_row())

        body = QHBoxLayout()
        self._table = QTableWidget(0, len(_COLUMNS))
        self._table.setHorizontalHeaderLabels(_COLUMNS)
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.itemSelectionChanged.connect(self._on_row_selected)
        body.addWidget(self._table, 2)

        body.addLayout(self._build_detail_panel(), 1)
        outer.addLayout(body, 1)

        self.refresh()

    def _build_auto_suggest_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self._auto_suggest_check = QCheckBox("Auto-suggest a reminder for leads scoring at/above")
        self._auto_suggest_check.setChecked(
            self._settings_repo.get(_SETTING_AUTO_SUGGEST_ENABLED, _DEFAULT_AUTO_SUGGEST_ENABLED)
        )
        self._auto_suggest_threshold = QDoubleSpinBox()
        self._auto_suggest_threshold.setRange(0, 100)
        self._auto_suggest_threshold.setValue(
            self._settings_repo.get(_SETTING_AUTO_SUGGEST_THRESHOLD, _DEFAULT_AUTO_SUGGEST_THRESHOLD)
        )
        days_label = QLabel(", due in")
        self._auto_suggest_days = QSpinBox()
        self._auto_suggest_days.setRange(1, 90)
        self._auto_suggest_days.setSuffix(" days")
        self._auto_suggest_days.setValue(
            int(self._settings_repo.get(_SETTING_AUTO_SUGGEST_DAYS_AHEAD, _DEFAULT_AUTO_SUGGEST_DAYS_AHEAD))
        )
        save_button = QPushButton("Save")
        save_button.setObjectName("SecondaryButton")
        save_button.clicked.connect(self._save_auto_suggest_settings)

        row.addWidget(self._auto_suggest_check)
        row.addWidget(self._auto_suggest_threshold)
        row.addWidget(days_label)
        row.addWidget(self._auto_suggest_days)
        row.addWidget(save_button)
        row.addStretch()
        return row

    def _build_search_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self._search_box = QLineEdit()
        self._search_box.setPlaceholderText("Search a lead by name to add a reminder for...")
        self._search_box.returnPressed.connect(self._search_leads)
        search_button = QPushButton("Search")
        search_button.setObjectName("SecondaryButton")
        search_button.clicked.connect(self._search_leads)
        self._show_completed_check = QCheckBox("Show completed")
        self._show_completed_check.toggled.connect(self.refresh)
        row.addWidget(self._search_box)
        row.addWidget(search_button)
        row.addWidget(self._show_completed_check)
        return row

    def _build_detail_panel(self) -> QVBoxLayout:
        col = QVBoxLayout()
        self._detail_heading = QLabel("Select a reminder (from the table or search above)")
        self._detail_heading.setStyleSheet("font-weight: 600;")
        col.addWidget(self._detail_heading)

        col.addWidget(QLabel("Due date"))
        self._due_date_edit = QDateEdit()
        self._due_date_edit.setCalendarPopup(True)
        col.addWidget(self._due_date_edit)

        col.addWidget(QLabel("Note"))
        self._note_edit = QTextEdit()
        self._note_edit.setPlaceholderText("What's this follow-up about...")
        col.addWidget(self._note_edit)

        button_row = QHBoxLayout()
        save_button = QPushButton("Save")
        save_button.clicked.connect(self._on_save)
        self._mark_done_button = QPushButton("Mark Done")
        self._mark_done_button.setObjectName("SecondaryButton")
        self._mark_done_button.clicked.connect(self._on_toggle_done)
        delete_button = QPushButton("Delete")
        delete_button.setObjectName("DangerButton")
        delete_button.clicked.connect(self._on_delete)
        button_row.addWidget(save_button)
        button_row.addWidget(self._mark_done_button)
        button_row.addWidget(delete_button)
        col.addLayout(button_row)
        col.addStretch()

        self._set_detail_enabled(False)
        return col

    def _set_detail_enabled(self, enabled: bool) -> None:
        for widget in (self._due_date_edit, self._note_edit, self._mark_done_button):
            widget.setEnabled(enabled)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        # See ati.extensions.crm.PipelinePage.showEvent - extension pages aren't
        # special-cased by MainWindow's nav-change refresh, so each page refreshes itself.
        super().showEvent(event)
        self.refresh()

    # -- data -----------------------------------------------------------------------------

    def refresh(self) -> None:
        # Preserve the current selection across a refresh (after Save/Mark Done/toggling
        # "Show completed") instead of unconditionally dropping it - the same bug fixed in
        # ati.extensions.crm.PipelinePage.refresh() and ati.extensions.email_draft.
        # EmailDraftPage.refresh() this session. Only actually clear the selection when the
        # previously-selected reminder is genuinely gone from the new (filtered) list - e.g.
        # it was deleted, or marked done while "Show completed" is off.
        previous_id = self._selected_reminder_id
        records = self._repo.list_all(include_completed=self._show_completed_check.isChecked())
        self._table.setRowCount(len(records))
        restored_row = None
        for row_index, record in enumerate(records):
            pipeline_record = self._crm_repo.get_by_company_id(record.company_id)
            values = [
                record.company_name,
                record.country or "",
                f"{record.lead_score:.0f}",
                pipeline_record.stage.title() if pipeline_record else "-",
                record.due_date,
                record.note,
                "Done" if record.completed else "Pending",
            ]
            for col_index, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col_index == 0:
                    item.setData(_REMINDER_ID_ROLE, record.id)
                self._table.setItem(row_index, col_index, item)
            if record.id == previous_id:
                restored_row = row_index
        if restored_row is not None:
            self._table.selectRow(restored_row)
            # selectRow() does NOT re-fire itemSelectionChanged when the row index was
            # already selected (Qt no-ops a redundant selection) - see the identical fix and
            # explanation in ati.extensions.crm.PipelinePage.refresh(), caught live via the
            # Pipeline<->Reminders wiring. Call it directly so the detail panel always
            # reflects current data, signal-fired or not.
            self._on_row_selected()
        else:
            # Caught live via screenshot: this branch used to only disable the detail
            # widgets (_set_detail_enabled(False)) without clearing the QTableWidget's own
            # selection state or the widgets' text - so e.g. after "Mark Done" hides the
            # selected row, a *different* row (whatever now occupies that index) stayed
            # visually highlighted while the detail panel kept showing the hidden reminder's
            # stale content. _clear_detail_panel() clears both.
            self._clear_detail_panel()

    def _clear_detail_panel(self) -> None:
        self._selected_reminder = None
        self._selected_reminder_id = None
        self._pending_company = None
        self._detail_heading.setText("Select a reminder (from the table or search above)")
        self._due_date_edit.setDate(QDate.currentDate())
        self._note_edit.clear()
        self._mark_done_button.setText("Mark Done")
        self._set_detail_enabled(False)
        self._table.blockSignals(True)
        self._table.clearSelection()
        self._table.blockSignals(False)

    def _on_row_selected(self) -> None:
        selected = self._table.selectedItems()
        if not selected:
            self._clear_detail_panel()
            return
        reminder_id = self._table.item(selected[0].row(), 0).data(_REMINDER_ID_ROLE)
        record = self._repo.get_by_id(reminder_id)
        if record is not None:
            self._load_reminder(record)

    def _load_reminder(self, record: Reminder) -> None:
        self._selected_reminder = record
        self._selected_reminder_id = record.id
        self._pending_company = None
        self._detail_heading.setText(f"{record.company_name or 'Lead'} - due {record.due_date}")
        self._set_detail_enabled(True)
        self._due_date_edit.setDate(QDate.fromString(record.due_date, "yyyy-MM-dd"))
        self._note_edit.setPlainText(record.note)
        self._mark_done_button.setText("Reopen" if record.completed else "Mark Done")

    def _load_new_reminder(self, company: Company) -> None:
        self._selected_reminder = None
        self._selected_reminder_id = None
        self._pending_company = company
        self._detail_heading.setText(f"New reminder for {company.name}")
        self._set_detail_enabled(True)
        days_ahead = int(self._settings_repo.get(_SETTING_AUTO_SUGGEST_DAYS_AHEAD, _DEFAULT_AUTO_SUGGEST_DAYS_AHEAD))
        self._due_date_edit.setDate(QDate.currentDate().addDays(days_ahead))
        self._note_edit.clear()
        self._mark_done_button.setText("Mark Done")

    def _search_leads(self) -> None:
        text = self._search_box.text().strip()
        if not text:
            return
        matches = self._company_repo.list_leads(text=text, limit=25, with_related=False)
        if not matches:
            QMessageBox.information(self, "No matches", f"No leads found matching {text!r}.")
            return
        dialog = _LeadPickerDialog(matches, self)
        if dialog.exec() == _LeadPickerDialog.DialogCode.Accepted and dialog.selected_company_id is not None:
            company = self._company_repo.get_by_id(dialog.selected_company_id, with_related=False)
            if company is not None:
                self._load_new_reminder(company)
                # Blocked: clearSelection() fires itemSelectionChanged -> _on_row_selected(),
                # whose empty-selection branch would otherwise immediately null back out the
                # _pending_company _load_new_reminder() just set (this exact regression hit
                # ati.extensions.email_draft live: picking a lead via search, then clicking
                # the primary action, failed with "no lead selected").
                self._table.blockSignals(True)
                self._table.clearSelection()
                self._table.blockSignals(False)

    def _on_save(self) -> None:
        due_date = self._due_date_edit.date().toString("yyyy-MM-dd")
        note = self._note_edit.toPlainText().strip()
        if self._selected_reminder is not None:
            self._repo.update(self._selected_reminder.id, due_date=due_date, note=note)
            self._selected_reminder_id = self._selected_reminder.id
        elif self._pending_company is not None and self._pending_company.id is not None:
            record = self._repo.add(self._pending_company.id, due_date, note)
            self._selected_reminder_id = record.id
            self._pending_company = None
        else:
            QMessageBox.information(self, "No reminder selected", "Search for and pick a lead first.")
            return
        self.refresh()
        QMessageBox.information(self, "Saved", "Reminder saved.")

    def _on_toggle_done(self) -> None:
        if self._selected_reminder is None:
            return
        self._repo.update(self._selected_reminder.id, completed=not self._selected_reminder.completed)
        self._selected_reminder_id = self._selected_reminder.id
        self.refresh()

    def _on_delete(self) -> None:
        if self._selected_reminder is None:
            return
        reply = QMessageBox.question(self, "Delete reminder", "Delete this reminder?")
        if reply == QMessageBox.StandardButton.Yes:
            self._repo.remove(self._selected_reminder.id)
            self._selected_reminder = None
            self._selected_reminder_id = None
            self.refresh()

    def _save_auto_suggest_settings(self) -> None:
        self._settings_repo.set(_SETTING_AUTO_SUGGEST_ENABLED, self._auto_suggest_check.isChecked())
        self._settings_repo.set(_SETTING_AUTO_SUGGEST_THRESHOLD, self._auto_suggest_threshold.value())
        self._settings_repo.set(_SETTING_AUTO_SUGGEST_DAYS_AHEAD, self._auto_suggest_days.value())
        QMessageBox.information(self, "Saved", "Auto-suggest settings updated.")


class _LeadPickerDialog(QDialog):
    """Minimal modal picker over a list of search matches - same shape as
    ati.extensions.crm._LeadPickerDialog / ati.extensions.email_draft._LeadPickerDialog,
    kept module-local per this repo's naming conventions rather than exported/shared."""

    def __init__(self, companies: list[Company], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Select a lead")
        self.resize(420, 320)
        layout = QVBoxLayout(self)

        self._list = QListWidget()
        for company in companies:
            item = QListWidgetItem(f"{company.name} - {company.country or 'unknown'} ({company.lead_score:.0f})")
            item.setData(_COMPANY_ID_ROLE, company.id)
            self._list.addItem(item)
        self._list.itemDoubleClicked.connect(self.accept)
        layout.addWidget(self._list)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def selected_company_id(self) -> int | None:
        item = self._list.currentItem()
        return item.data(_COMPANY_ID_ROLE) if item else None
