"""CRM / pipeline tracking - the first real (non-design-reference) extension module. Tracks
a lead's status through Anmac's own outreach process (new -> contacted -> replied ->
negotiating -> won/lost) with notes and a follow-up date, entirely in a table this module
owns (`crm_pipeline`) - core files/schema are untouched, per ati/extensions/README.md.

Wiring:
  - on_register() creates crm_pipeline if it doesn't exist yet (idempotent, like
    DatabaseManager's own migrations) and attaches to HOOK_POST_PERSIST so a company scoring
    at/above a configurable threshold is auto-added to the pipeline the moment it's saved,
    from a GUI- or Telegram-triggered search alike. Auto-add is a starting point, not a
    ceiling: leads can also be added manually from the Pipeline page's own search box, so a
    promising lead that didn't clear the score threshold isn't unreachable.
  - Auto-add's on/off flag and threshold are themselves stored via the generic
    SettingsRepository (extension-prefixed keys), not AppSettings - so no core settings
    model changes were needed either, and they're editable right from the Pipeline page.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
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
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ati.core.db import DatabaseManager
from ati.core.models import Company, utc_now_iso
from ati.core.repository import CompanyRepository, SettingsRepository
from ati.extensions.base import AppContext, ExtensionModule
from ati.orchestration.hooks import HOOK_POST_PERSIST

if TYPE_CHECKING:
    # Local (not module-level) import at the actual call sites below - see the matching
    # note in ati.extensions.reminders. A top-level import here would be a real circular
    # import, since ati.extensions.reminders imports CrmRepository from this module too.
    from ati.extensions.reminders import ReminderRepository

logger = logging.getLogger(__name__)

PIPELINE_STAGES: list[str] = ["new", "contacted", "replied", "negotiating", "won", "lost"]
_DEFAULT_STAGE = "new"

_SETTING_AUTO_ADD_ENABLED = "crm_auto_add_enabled"
_SETTING_AUTO_ADD_THRESHOLD = "crm_auto_add_threshold"
_DEFAULT_AUTO_ADD_ENABLED = True
_DEFAULT_AUTO_ADD_THRESHOLD = 70.0

# One-time backfill (ati.extensions.crm.CrmExtension._migrate_legacy_follow_up_dates): moves
# any pre-existing crm_pipeline.follow_up_date value into a lead_reminders row exactly once,
# since the Pipeline follow-up field is now a live view onto ReminderRepository instead of
# owning its own date - see PipelinePage._save_detail/_on_row_selected below. The
# crm_pipeline.follow_up_date column itself is never dropped or altered (additive-only
# migrations only, per CLAUDE.md) - it just stops being read/written after this point.
_SETTING_FOLLOWUP_MIGRATED = "crm_followup_migrated_to_reminders"
_MIGRATED_FOLLOWUP_NOTE = "Pipeline follow-up (migrated)"
_PIPELINE_FOLLOWUP_NOTE = "Pipeline follow-up"


# ----------------------------------------------------------------------------------------
# Data + persistence
# ----------------------------------------------------------------------------------------


@dataclass
class CrmRecord:
    company_id: int
    stage: str = _DEFAULT_STAGE
    notes: str = ""
    # No follow_up_date field: the Pipeline follow-up date is a live view onto
    # ReminderRepository.get_earliest_pending() (see PipelinePage), not owned here anymore -
    # crm_pipeline.follow_up_date is legacy-only (see _SETTING_FOLLOWUP_MIGRATED above).
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    # Populated only by list_all()'s join against companies - not part of crm_pipeline itself.
    company_name: str = ""
    country: str | None = None
    lead_score: float = 0.0


class CrmRepository:
    """Owns the crm_pipeline table end to end: schema, and all reads/writes against it.
    company_id is UNIQUE, so a company has at most one pipeline record - add_or_get() is
    the idempotent entry point both the auto-add hook and the manual "Add to Pipeline"
    action use, and ON DELETE CASCADE means deleting a company (from the core Leads page)
    silently removes its pipeline record too, with no extension-side cleanup needed."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def ensure_schema(self) -> None:
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS crm_pipeline (
                 id             INTEGER PRIMARY KEY AUTOINCREMENT,
                 company_id     INTEGER NOT NULL UNIQUE REFERENCES companies(id) ON DELETE CASCADE,
                 stage          TEXT NOT NULL DEFAULT 'new',
                 notes          TEXT NOT NULL DEFAULT '',
                 follow_up_date TEXT,
                 created_at     TEXT NOT NULL,
                 updated_at     TEXT NOT NULL
               )"""
        )
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_crm_pipeline_stage ON crm_pipeline(stage)")

    @staticmethod
    def _row_to_record(row) -> CrmRecord:
        return CrmRecord(
            company_id=row["company_id"],
            stage=row["stage"],
            notes=row["notes"] or "",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            company_name=row["name"] if "name" in row.keys() else "",
            country=row["country"] if "country" in row.keys() else None,
            lead_score=row["lead_score"] if "lead_score" in row.keys() else 0.0,
        )

    def get_by_company_id(self, company_id: int) -> CrmRecord | None:
        row = self._db.query_one("SELECT * FROM crm_pipeline WHERE company_id = ?", (company_id,))
        return self._row_to_record(row) if row else None

    def add_or_get(self, company_id: int, stage: str = _DEFAULT_STAGE) -> CrmRecord:
        """Idempotent: returns the existing record if this company is already in the
        pipeline, otherwise creates one at `stage`."""
        existing = self.get_by_company_id(company_id)
        if existing is not None:
            return existing
        now = utc_now_iso()
        self._db.execute(
            "INSERT INTO crm_pipeline (company_id, stage, notes, follow_up_date, created_at, updated_at) "
            "VALUES (?, ?, '', NULL, ?, ?)",
            (company_id, stage, now, now),
        )
        return CrmRecord(company_id=company_id, stage=stage, created_at=now, updated_at=now)

    def update(self, company_id: int, *, stage: str | None = None, notes: str | None = None) -> None:
        """Partial update - only fields explicitly passed are changed. No follow_up_date
        parameter: that's edited via ReminderRepository.set_or_create_earliest() now (see
        PipelinePage._save_detail), not stored on crm_pipeline."""
        record = self.get_by_company_id(company_id)
        if record is None:
            return
        new_stage = stage if stage is not None else record.stage
        new_notes = notes if notes is not None else record.notes
        self._db.execute(
            "UPDATE crm_pipeline SET stage = ?, notes = ?, updated_at = ? WHERE company_id = ?",
            (new_stage, new_notes, utc_now_iso(), company_id),
        )

    def remove(self, company_id: int) -> None:
        self._db.execute("DELETE FROM crm_pipeline WHERE company_id = ?", (company_id,))

    def list_all(self) -> list[CrmRecord]:
        rows = self._db.query(
            "SELECT p.*, c.name, c.country, c.lead_score FROM crm_pipeline p "
            "JOIN companies c ON c.id = p.company_id "
            "ORDER BY p.updated_at DESC"
        )
        return [self._row_to_record(r) for r in rows]


# ----------------------------------------------------------------------------------------
# Extension registration
# ----------------------------------------------------------------------------------------


class CrmExtension(ExtensionModule):
    name = "crm"
    version = "0.1.0"

    def on_register(self, context: AppContext) -> None:
        self._db = context.db
        self._repo = CrmRepository(context.db)
        self._repo.ensure_schema()
        self._settings_repo = SettingsRepository(context.db)
        self._company_repo = CompanyRepository(context.db)

        # Cross-extension: see the matching note in ati.extensions.reminders.
        # ReminderExtension.on_register() - order between the two isn't guaranteed, so each
        # side ensures the other's (idempotent) schema itself.
        from ati.extensions.reminders import ReminderRepository

        self._reminder_repo = ReminderRepository(context.db)
        self._reminder_repo.ensure_schema()
        self._migrate_legacy_follow_up_dates()

        context.register_pipeline_hook(HOOK_POST_PERSIST, self._on_post_persist)
        context.register_sidebar_page("Pipeline", self._build_page)

    def _migrate_legacy_follow_up_dates(self) -> None:
        """One-time backfill: copies any pre-existing crm_pipeline.follow_up_date value into
        a lead_reminders row, now that the Pipeline follow-up field reads/writes through
        ReminderRepository instead. Guarded by a settings flag so it only ever runs once;
        skips a company that already has a pending reminder (never clobbers/duplicates)."""
        if self._settings_repo.get(_SETTING_FOLLOWUP_MIGRATED, False):
            return
        rows = self._db.query(
            "SELECT company_id, follow_up_date FROM crm_pipeline WHERE follow_up_date IS NOT NULL"
        )
        for row in rows:
            if self._reminder_repo.get_earliest_pending(row["company_id"]) is None:
                self._reminder_repo.set_or_create_earliest(
                    row["company_id"], row["follow_up_date"], _MIGRATED_FOLLOWUP_NOTE
                )
        self._settings_repo.set(_SETTING_FOLLOWUP_MIGRATED, True)

    def _on_post_persist(self, company: Company) -> None:
        if company.id is None:
            return
        enabled = self._settings_repo.get(_SETTING_AUTO_ADD_ENABLED, _DEFAULT_AUTO_ADD_ENABLED)
        if not enabled:
            return
        threshold = self._settings_repo.get(_SETTING_AUTO_ADD_THRESHOLD, _DEFAULT_AUTO_ADD_THRESHOLD)
        if company.lead_score >= threshold:
            self._repo.add_or_get(company.id)

    def _build_page(self) -> QWidget:
        return PipelinePage(self._repo, self._company_repo, self._settings_repo, self._reminder_repo)

    def get_extension_points(self) -> dict[str, str]:
        return {HOOK_POST_PERSIST: "Auto-adds companies scoring at/above the configured threshold"}


# ----------------------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------------------

_COLUMNS = ["Company", "Country", "Score", "Stage", "Follow-up", "Updated"]
_COMPANY_ID_ROLE = Qt.ItemDataRole.UserRole


class PipelinePage(QWidget):
    def __init__(
        self, repo: CrmRepository, company_repo: CompanyRepository,
        settings_repo: SettingsRepository, reminder_repo: "ReminderRepository", parent=None,
    ) -> None:
        super().__init__(parent)
        self._repo = repo
        self._company_repo = company_repo
        self._settings_repo = settings_repo
        self._reminder_repo = reminder_repo
        self._selected_company_id: int | None = None

        outer = QVBoxLayout(self)
        title = QLabel("Pipeline")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        outer.addWidget(title)

        outer.addLayout(self._build_auto_add_row())
        outer.addLayout(self._build_add_lead_row())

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

    def _build_auto_add_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self._auto_add_check = QCheckBox("Auto-add leads scoring at/above")
        self._auto_add_check.setChecked(
            self._settings_repo.get(_SETTING_AUTO_ADD_ENABLED, _DEFAULT_AUTO_ADD_ENABLED)
        )
        self._auto_add_threshold = QDoubleSpinBox()
        self._auto_add_threshold.setRange(0, 100)
        self._auto_add_threshold.setValue(
            self._settings_repo.get(_SETTING_AUTO_ADD_THRESHOLD, _DEFAULT_AUTO_ADD_THRESHOLD)
        )
        save_button = QPushButton("Save")
        save_button.setObjectName("SecondaryButton")
        save_button.clicked.connect(self._save_auto_add_settings)

        row.addWidget(self._auto_add_check)
        row.addWidget(self._auto_add_threshold)
        row.addWidget(save_button)
        row.addStretch()
        return row

    def _build_add_lead_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self._add_search = QLineEdit()
        self._add_search.setPlaceholderText("Search a lead by name to add to the pipeline...")
        self._add_search.returnPressed.connect(self._search_leads_to_add)
        search_button = QPushButton("Search")
        search_button.setObjectName("SecondaryButton")
        search_button.clicked.connect(self._search_leads_to_add)
        row.addWidget(self._add_search)
        row.addWidget(search_button)
        return row

    def _build_detail_panel(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.addWidget(QLabel("Stage"))
        self._stage_combo = QComboBox()
        self._stage_combo.addItems(PIPELINE_STAGES)
        col.addWidget(self._stage_combo)

        col.addWidget(QLabel("Follow-up date"))
        follow_up_row = QHBoxLayout()
        self._follow_up_edit = QDateEdit()
        self._follow_up_edit.setCalendarPopup(True)
        self._follow_up_clear = QCheckBox("No follow-up set")
        self._follow_up_clear.toggled.connect(self._follow_up_edit.setDisabled)
        follow_up_row.addWidget(self._follow_up_edit)
        follow_up_row.addWidget(self._follow_up_clear)
        col.addLayout(follow_up_row)

        col.addWidget(QLabel("Notes"))
        self._notes_edit = QTextEdit()
        self._notes_edit.setPlaceholderText("Outreach notes for this lead...")
        col.addWidget(self._notes_edit)

        button_row = QHBoxLayout()
        save_button = QPushButton("Save")
        save_button.clicked.connect(self._save_detail)
        remove_button = QPushButton("Remove from Pipeline")
        remove_button.setObjectName("DangerButton")
        remove_button.clicked.connect(self._remove_selected)
        button_row.addWidget(save_button)
        button_row.addWidget(remove_button)
        col.addLayout(button_row)
        col.addStretch()

        self._set_detail_enabled(False)
        return col

    def _set_detail_enabled(self, enabled: bool) -> None:
        for widget in (self._stage_combo, self._follow_up_edit, self._follow_up_clear, self._notes_edit):
            widget.setEnabled(enabled)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        # Fires whenever this page becomes the visible widget in MainWindow's
        # QStackedWidget (Qt delivers showEvent on that transition automatically) - so data
        # added elsewhere (auto-add from a search that finished while on another page, or a
        # manual add from this page's own picker) is never stale when you switch here. Since
        # MainWindow only special-cases a refresh call for its own Dashboard page on nav
        # change, this keeps the extension fully self-refreshing without any core file edit.
        super().showEvent(event)
        self.refresh()

    # -- data -----------------------------------------------------------------------------

    def refresh(self) -> None:
        # Preserve the current selection across a refresh (e.g. the one _save_detail()
        # triggers right after Save) instead of unconditionally dropping it - otherwise
        # every Save kicks the user out of the record they were just editing, forcing them
        # to re-click the row to keep working on it. Only actually clear the selection when
        # the previously-selected company is genuinely gone from the new list (e.g. removed).
        previous_selection = self._selected_company_id
        records = self._repo.list_all()
        self._table.setRowCount(len(records))
        restored_row = None
        for row_index, record in enumerate(records):
            earliest_reminder = self._reminder_repo.get_earliest_pending(record.company_id)
            values = [
                record.company_name,
                record.country or "",
                f"{record.lead_score:.0f}",
                record.stage.title(),
                earliest_reminder.due_date if earliest_reminder else "",
                record.updated_at[:10],
            ]
            for col_index, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col_index == 0:
                    item.setData(_COMPANY_ID_ROLE, record.company_id)
                self._table.setItem(row_index, col_index, item)
            if record.company_id == previous_selection:
                restored_row = row_index
        if restored_row is not None:
            self._table.selectRow(restored_row)
            # selectRow() does NOT re-fire itemSelectionChanged when the row index was
            # already selected (Qt no-ops a redundant selection - confirmed live: after
            # marking a reminder Done on the Reminders page, re-selecting the *same* Pipeline
            # row left the follow-up field showing stale data, since setItem() replacing
            # cell contents doesn't clear the selection either). Call it directly so the
            # detail panel always reflects current data, signal-fired or not.
            self._on_row_selected()
        else:
            self._clear_detail_panel()

    def _clear_detail_panel(self) -> None:
        # Clears both the Python-side selection tracking AND the QTableWidget's own
        # selection state / the detail widgets' text - disabling alone (the original
        # version of this method) left a stale row highlighted and stale field contents
        # visible whenever the previously-selected record dropped out of the list (e.g.
        # removed). Caught live via the identical bug in ati.extensions.reminders (there,
        # "Mark Done" hits this path on every routine use, making it far more visible).
        self._selected_company_id = None
        self._stage_combo.setCurrentIndex(0)
        self._notes_edit.clear()
        self._follow_up_clear.setChecked(True)
        self._set_detail_enabled(False)
        self._table.blockSignals(True)
        self._table.clearSelection()
        self._table.blockSignals(False)

    def _current_company_id(self) -> int | None:
        selected = self._table.selectedItems()
        if not selected:
            return None
        return self._table.item(selected[0].row(), 0).data(_COMPANY_ID_ROLE)

    def _on_row_selected(self) -> None:
        company_id = self._current_company_id()
        if company_id is None:
            self._clear_detail_panel()
            return
        record = self._repo.get_by_company_id(company_id)
        if record is None:
            self._clear_detail_panel()
            return
        self._selected_company_id = company_id
        self._set_detail_enabled(True)
        self._stage_combo.setCurrentText(record.stage)
        self._notes_edit.setPlainText(record.notes)
        earliest_reminder = self._reminder_repo.get_earliest_pending(company_id)
        if earliest_reminder is not None:
            self._follow_up_clear.setChecked(False)
            self._follow_up_edit.setDate(QDate.fromString(earliest_reminder.due_date, "yyyy-MM-dd"))
        else:
            self._follow_up_clear.setChecked(True)

    def _save_detail(self) -> None:
        if self._selected_company_id is None:
            return
        follow_up = (
            None if self._follow_up_clear.isChecked()
            else self._follow_up_edit.date().toString("yyyy-MM-dd")
        )
        self._repo.update(
            self._selected_company_id,
            stage=self._stage_combo.currentText(),
            notes=self._notes_edit.toPlainText(),
        )
        # The follow-up date is a live view onto the earliest pending reminder for this
        # company - see ReminderRepository.set_or_create_earliest - not stored on
        # crm_pipeline anymore.
        self._reminder_repo.set_or_create_earliest(self._selected_company_id, follow_up, _PIPELINE_FOLLOWUP_NOTE)
        self.refresh()
        QMessageBox.information(self, "Saved", "Pipeline entry updated.")

    def _remove_selected(self) -> None:
        if self._selected_company_id is None:
            return
        reply = QMessageBox.question(self, "Remove from pipeline", "Remove this lead from the pipeline?")
        if reply == QMessageBox.StandardButton.Yes:
            self._repo.remove(self._selected_company_id)
            self.refresh()

    def _save_auto_add_settings(self) -> None:
        self._settings_repo.set(_SETTING_AUTO_ADD_ENABLED, self._auto_add_check.isChecked())
        self._settings_repo.set(_SETTING_AUTO_ADD_THRESHOLD, self._auto_add_threshold.value())
        QMessageBox.information(self, "Saved", "Auto-add settings updated.")

    def _search_leads_to_add(self) -> None:
        text = self._add_search.text().strip()
        if not text:
            return
        matches = self._company_repo.list_leads(text=text, limit=25, with_related=False)
        if not matches:
            QMessageBox.information(self, "No matches", f"No leads found matching {text!r}.")
            return
        dialog = _LeadPickerDialog(matches, self)
        if dialog.exec() == _LeadPickerDialog.DialogCode.Accepted and dialog.selected_company_id is not None:
            self._repo.add_or_get(dialog.selected_company_id)
            self._add_search.clear()
            self.refresh()


class _LeadPickerDialog(QDialog):
    """Minimal modal picker over a list of search matches: double-click (or select + OK)
    to choose one."""

    def __init__(self, companies: list[Company], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Select a lead to add")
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
