"""Email-draft outreach extension - the "Email generation" candidate module from
ati/extensions/README.md. Drafts a personalized outreach email from a lead's existing AI
summary (ati.ai.summarizer.summarize_company output) and lets the user review, edit, copy,
and re-generate it. Consistent with the app's "never sends email" policy: this module has
no SMTP/send capability at all - only text generation into an extension-owned table.

Wiring:
  - on_register() creates email_drafts if it doesn't exist yet (idempotent, like
    CrmRepository.ensure_schema()) and adds an "Outreach" sidebar page. No pipeline hook is
    attached - drafting is user-triggered from the page itself, not tied to a search event.
  - generate_draft() takes an OpenAIClient/AiCache as parameters rather than constructing
    them internally, so it's unit-testable with a mock client (see test_ai_client.py's
    mocking style) the same way ai.summarizer.summarize_company is. The extension builds a
    fresh client/cache/budget-guard on every "Generate" click (see _build_ai_client) so a
    budget-cap change made in Settings takes effect immediately, mirroring
    orchestration/factory.py::build_pipeline.
  - The actual generate_draft() call runs on a background QThread (_DraftGenerationWorker),
    the same pattern ati.orchestration.worker.SearchWorker uses for SearchPipeline - calling
    it directly from the button handler would block the whole GUI for the duration of the
    OpenAI network call.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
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
from PySide6.QtCore import QObject, Qt, QThread, Signal

from ati.ai.cache import AiCache
from ati.ai.client import OpenAIClient
from ati.ai.prompts import EMAIL_DRAFT_SYSTEM, build_email_draft_prompt
from ati.config.constants import CACHE_TTL_DAYS
from ati.config.secrets import get_secret
from ati.config.settings import AppSettings
from ati.connectors.base import BudgetGuard
from ati.core.db import DatabaseManager
from ati.core.models import AiSummary, Company, Contact, utc_now_iso
from ati.core.repository import ApiUsageRepository, CompanyRepository, SettingsRepository
from ati.extensions.base import AppContext, ExtensionModule

logger = logging.getLogger(__name__)


# ----------------------------------------------------------------------------------------
# Data + persistence
# ----------------------------------------------------------------------------------------


@dataclass
class EmailDraft:
    company_id: int
    contact_id: int | None = None
    subject: str = ""
    body: str = ""
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    # Populated only by list_all()'s join against companies - not part of email_drafts itself.
    company_name: str = ""
    country: str | None = None
    lead_score: float = 0.0


class EmailDraftRepository:
    """Owns the email_drafts table end to end. company_id is UNIQUE - a company has at most
    one draft, so save() upserts (overwrites) rather than accumulating duplicates, matching
    ati.extensions.crm.CrmRepository's one-record-per-company pattern. ON DELETE CASCADE
    means deleting a company from the core Leads page removes its draft too, no extension-
    side cleanup needed."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def ensure_schema(self) -> None:
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS email_drafts (
                 id          INTEGER PRIMARY KEY AUTOINCREMENT,
                 company_id  INTEGER NOT NULL UNIQUE REFERENCES companies(id) ON DELETE CASCADE,
                 contact_id  INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
                 subject     TEXT NOT NULL DEFAULT '',
                 body        TEXT NOT NULL DEFAULT '',
                 created_at  TEXT NOT NULL,
                 updated_at  TEXT NOT NULL
               )"""
        )

    @staticmethod
    def _row_to_record(row) -> EmailDraft:
        return EmailDraft(
            company_id=row["company_id"],
            contact_id=row["contact_id"],
            subject=row["subject"] or "",
            body=row["body"] or "",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            company_name=row["name"] if "name" in row.keys() else "",
            country=row["country"] if "country" in row.keys() else None,
            lead_score=row["lead_score"] if "lead_score" in row.keys() else 0.0,
        )

    def get_by_company_id(self, company_id: int) -> EmailDraft | None:
        row = self._db.query_one("SELECT * FROM email_drafts WHERE company_id = ?", (company_id,))
        return self._row_to_record(row) if row else None

    def save(self, company_id: int, contact_id: int | None, subject: str, body: str) -> EmailDraft:
        existing = self.get_by_company_id(company_id)
        now = utc_now_iso()
        created_at = existing.created_at if existing else now
        self._db.execute(
            """INSERT INTO email_drafts (company_id, contact_id, subject, body, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(company_id) DO UPDATE SET
                 contact_id = excluded.contact_id, subject = excluded.subject,
                 body = excluded.body, updated_at = excluded.updated_at""",
            (company_id, contact_id, subject, body, created_at, now),
        )
        return EmailDraft(
            company_id=company_id, contact_id=contact_id, subject=subject, body=body,
            created_at=created_at, updated_at=now,
        )

    def remove(self, company_id: int) -> None:
        self._db.execute("DELETE FROM email_drafts WHERE company_id = ?", (company_id,))

    def list_all(self) -> list[EmailDraft]:
        rows = self._db.query(
            "SELECT d.*, c.name, c.country, c.lead_score FROM email_drafts d "
            "JOIN companies c ON c.id = d.company_id ORDER BY d.updated_at DESC"
        )
        return [self._row_to_record(r) for r in rows]


# ----------------------------------------------------------------------------------------
# AI generation
# ----------------------------------------------------------------------------------------


def generate_draft(
    client: OpenAIClient, cache: AiCache, company: Company, contact: Contact | None,
) -> tuple[str, str] | None:
    """Returns (subject, body) or None if there's no summary to draft from, the AI client
    is unconfigured, or the daily budget is exhausted (OpenAIClient.chat_json's contract).
    Cached by a hash of the company's summary + chosen contact, so re-clicking "Generate"
    for the same lead/contact without any underlying change doesn't re-spend."""
    summary: AiSummary | None = company.ai_summary_data
    if summary is None:
        return None

    contact_key = f"{contact.name}:{contact.title}" if contact else "none"
    payload = {"company_id": company.id, "contact": contact_key, "summary": summary.to_json_dict()}
    content_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    cache_key = f"email_draft:{content_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached.get("subject", ""), cached.get("body", "")

    product = ", ".join(company.product_tags) or "our products"
    prompt = build_email_draft_prompt(
        company.name, company.country, product,
        contact.name if contact else None, contact.title if contact else None,
        summary,
    )
    result = client.chat_json("email_draft", EMAIL_DRAFT_SYSTEM, prompt)
    if not result or not result.get("subject") or not result.get("body"):
        return None

    subject, body = result["subject"], result["body"]
    cache.set(
        cache_key, "email_draft", {"subject": subject, "body": body},
        ttl_days=CACHE_TTL_DAYS["email_draft"], model_used=client.model,
    )
    return subject, body


def _build_ai_client(db: DatabaseManager) -> tuple[OpenAIClient, AiCache]:
    """Fresh OpenAIClient/BudgetGuard built from current settings/secrets on every call -
    same rationale as orchestration/factory.py::build_pipeline: a Settings change (budget
    cap, AI model) takes effect on the very next "Generate" click."""
    settings = AppSettings.load(SettingsRepository(db))
    usage_repo = ApiUsageRepository(db)
    budget_guard = BudgetGuard(usage_repo, settings.daily_budget_usd)
    client = OpenAIClient(get_secret("openai_api_key"), settings.ai_model, budget_guard, usage_repo)
    return client, AiCache(db)


class _DraftGenerationWorker(QObject):
    """Runs generate_draft() (a blocking OpenAI HTTP call) on a background QThread, the
    same way ati.orchestration.worker.SearchWorker keeps SearchPipeline calls off the GUI
    thread - calling generate_draft() directly from a button handler would freeze the whole
    app for the duration of the network call, which is exactly what that pattern exists to
    avoid."""

    finished = Signal(object)  # tuple[str, str] | None

    def __init__(self, db: DatabaseManager, company: Company, contact: Contact | None) -> None:
        super().__init__()
        self._db = db
        self._company = company
        self._contact = contact

    def run(self) -> None:
        client, cache = _build_ai_client(self._db)
        result = generate_draft(client, cache, self._company, self._contact)
        self.finished.emit(result)


# ----------------------------------------------------------------------------------------
# Extension registration
# ----------------------------------------------------------------------------------------


class EmailDraftExtension(ExtensionModule):
    name = "email_draft"
    version = "0.1.0"

    def on_register(self, context: AppContext) -> None:
        self._db = context.db
        self._repo = EmailDraftRepository(context.db)
        self._repo.ensure_schema()
        self._company_repo = CompanyRepository(context.db)

        context.register_sidebar_page("Outreach", self._build_page)

    def _build_page(self) -> QWidget:
        return EmailDraftPage(self._db, self._repo, self._company_repo)


# ----------------------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------------------

_COLUMNS = ["Company", "Country", "Score", "Updated"]
_COMPANY_ID_ROLE = Qt.ItemDataRole.UserRole


class EmailDraftPage(QWidget):
    def __init__(
        self, db: DatabaseManager, repo: EmailDraftRepository, company_repo: CompanyRepository, parent=None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._repo = repo
        self._company_repo = company_repo
        self._current_company: Company | None = None
        self._thread: QThread | None = None
        self._worker: _DraftGenerationWorker | None = None
        self._pending_company: Company | None = None
        self._pending_contact_id: int | None = None

        outer = QVBoxLayout(self)
        title = QLabel("Outreach")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        outer.addWidget(title)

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

        body.addLayout(self._build_detail_panel(), 2)
        outer.addLayout(body, 1)

        self.refresh()

    def _build_search_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self._search_box = QLineEdit()
        self._search_box.setPlaceholderText("Search a lead by name to draft an email for...")
        self._search_box.returnPressed.connect(self._search_leads)
        search_button = QPushButton("Search")
        search_button.setObjectName("SecondaryButton")
        search_button.clicked.connect(self._search_leads)
        row.addWidget(self._search_box)
        row.addWidget(search_button)
        return row

    def _build_detail_panel(self) -> QVBoxLayout:
        col = QVBoxLayout()
        self._detail_heading = QLabel("Select a lead (from the table or search above)")
        self._detail_heading.setStyleSheet("font-weight: 600;")
        col.addWidget(self._detail_heading)

        col.addWidget(QLabel("Address to"))
        self._contact_combo = QComboBox()
        col.addWidget(self._contact_combo)

        col.addWidget(QLabel("Subject"))
        self._subject_edit = QLineEdit()
        col.addWidget(self._subject_edit)

        col.addWidget(QLabel("Body"))
        self._body_edit = QTextEdit()
        self._body_edit.setPlaceholderText("Click \"Generate Draft\" or write your own...")
        col.addWidget(self._body_edit, 1)

        button_row = QHBoxLayout()
        self._generate_button = QPushButton("Generate Draft")
        self._generate_button.clicked.connect(self._on_generate)
        save_button = QPushButton("Save")
        save_button.setObjectName("SecondaryButton")
        save_button.clicked.connect(self._on_save)
        copy_button = QPushButton("Copy to Clipboard")
        copy_button.setObjectName("SecondaryButton")
        copy_button.clicked.connect(self._on_copy)
        delete_button = QPushButton("Delete Draft")
        delete_button.setObjectName("DangerButton")
        delete_button.clicked.connect(self._on_delete)
        button_row.addWidget(self._generate_button)
        button_row.addWidget(save_button)
        button_row.addWidget(copy_button)
        button_row.addWidget(delete_button)
        col.addLayout(button_row)

        self._set_detail_enabled(False)
        return col

    def _set_detail_enabled(self, enabled: bool) -> None:
        for widget in (self._contact_combo, self._subject_edit, self._body_edit):
            widget.setEnabled(enabled)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        # See ati.extensions.crm.PipelinePage.showEvent - extension pages aren't
        # special-cased by MainWindow's nav-change refresh, so each page refreshes itself.
        super().showEvent(event)
        self.refresh()

    # -- data -----------------------------------------------------------------------------

    def refresh(self) -> None:
        # list_all() sorts by updated_at DESC, so a company's row moves after every Save/
        # Generate - without re-selecting it here, the table's highlight goes stale (or
        # disappears) right after the action that's supposed to confirm it worked, even
        # though _current_company/the detail panel are still correct. blockSignals avoids
        # re-triggering _on_row_selected (which would re-fetch from the repo and reset the
        # contact combo/fields we already just populated with the same data).
        current_company_id = self._current_company.id if self._current_company else None
        records = self._repo.list_all()
        self._table.setRowCount(len(records))
        restored_row = None
        for row_index, record in enumerate(records):
            values = [record.company_name, record.country or "", f"{record.lead_score:.0f}", record.updated_at[:10]]
            for col_index, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col_index == 0:
                    item.setData(_COMPANY_ID_ROLE, record.company_id)
                self._table.setItem(row_index, col_index, item)
            if record.company_id == current_company_id:
                restored_row = row_index
        if restored_row is not None:
            self._table.blockSignals(True)
            self._table.selectRow(restored_row)
            self._table.blockSignals(False)

    def _clear_detail_panel(self) -> None:
        # Same class of bug as ati.extensions.crm/reminders: disabling the detail widgets
        # alone left their stale text/contact-combo visible (just grayed out) after a
        # manual deselect. Not wired into refresh(), unlike the CRM/Reminders equivalent -
        # here _current_company legitimately isn't in the drafts list most of the time
        # (a freshly search-picked lead with no draft yet, or one just deleted to allow an
        # immediate regenerate), so refresh() deliberately leaves it alone.
        self._current_company = None
        self._detail_heading.setText("Select a lead (from the table or search above)")
        self._contact_combo.clear()
        self._subject_edit.clear()
        self._body_edit.clear()
        self._set_detail_enabled(False)

    def _on_row_selected(self) -> None:
        selected = self._table.selectedItems()
        if not selected:
            self._clear_detail_panel()
            return
        company_id = self._table.item(selected[0].row(), 0).data(_COMPANY_ID_ROLE)
        company = self._company_repo.get_by_id(company_id)
        if company is not None:
            self._load_company(company)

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
            company = self._company_repo.get_by_id(dialog.selected_company_id)
            if company is not None:
                self._load_company(company)
                # Blocked: clearSelection() fires itemSelectionChanged -> _on_row_selected(),
                # whose empty-selection branch would otherwise immediately null back out the
                # _current_company _load_company() just set (regression caught live: Generate
                # Draft failed with "Search for and select a lead first." right after picking
                # a lead from this exact search dialog).
                self._table.blockSignals(True)
                self._table.clearSelection()
                self._table.blockSignals(False)

    def _load_company(self, company: Company) -> None:
        self._current_company = company
        self._detail_heading.setText(f"{company.name} - {company.country or 'unknown'} ({company.lead_score:.0f})")
        self._set_detail_enabled(True)

        self._contact_combo.clear()
        self._contact_combo.addItem("No named contact (general greeting)", userData=None)
        default_index = 0
        for i, contact in enumerate(company.contacts, start=1):
            label = " - ".join(p for p in [contact.name, contact.title] if p) or "Contact"
            self._contact_combo.addItem(label, userData=contact.id)
            if contact.is_decision_maker and default_index == 0:
                default_index = i
        self._contact_combo.setCurrentIndex(default_index)

        draft = self._repo.get_by_company_id(company.id) if company.id is not None else None
        self._subject_edit.setText(draft.subject if draft else "")
        self._body_edit.setPlainText(draft.body if draft else "")
        if draft and draft.contact_id is not None:
            match_index = self._contact_combo.findData(draft.contact_id)
            if match_index >= 0:
                self._contact_combo.setCurrentIndex(match_index)

    def _selected_contact(self) -> Contact | None:
        if self._current_company is None:
            return None
        contact_id = self._contact_combo.currentData()
        if contact_id is None:
            return None
        return next((c for c in self._current_company.contacts if c.id == contact_id), None)

    def _on_generate(self) -> None:
        company = self._current_company
        if company is None or company.id is None:
            QMessageBox.information(self, "No lead selected", "Search for and select a lead first.")
            return
        if company.ai_summary_data is None:
            QMessageBox.information(
                self, "No AI summary yet",
                "This lead doesn't have an AI summary yet - re-run a search that covers it first.",
            )
            return
        if self._thread is not None:
            return  # a generation is already in flight; the button is disabled but guard anyway

        contact = self._selected_contact()
        # Stashed on self (not passed via a lambda closure) so the finished-signal
        # connection below can be a plain bound-method connect() - see the note on
        # _on_generate_finished for why that matters for thread safety.
        self._pending_company = company
        self._pending_contact_id = contact.id if contact else None
        self._generate_button.setEnabled(False)
        self._generate_button.setText("Generating...")

        self._thread = QThread()
        self._worker = _DraftGenerationWorker(self._db, company, contact)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.finished.connect(self._on_generate_finished)
        self._thread.start()

    def _on_generate_finished(self, result: tuple[str, str] | None) -> None:
        # IMPORTANT: this must stay a direct connect(self._on_generate_finished) - never
        # `.connect(lambda result: self._on_generate_finished(...))`. Qt/PySide only
        # recognizes a *bound method of a QObject* as having thread affinity and
        # auto-upgrades the connection to a queued one across threads; a lambda has no such
        # affinity, so the signal (emitted from the worker thread) would invoke this
        # handler - including direct widget mutation - ON the worker thread instead of the
        # GUI thread. That produced real crashes/warnings ("QObject: Cannot create children
        # for a parent that is in a different thread") when first written this way. See
        # ati.orchestration.worker.SearchWorker + search_page.py for the same pattern.
        company = self._pending_company
        contact_id = self._pending_contact_id
        self._generate_button.setEnabled(True)
        self._generate_button.setText("Generate Draft")
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait()
        self._thread = None
        self._worker = None

        if company is None:
            return
        if result is None:
            QMessageBox.warning(
                self, "Couldn't generate a draft",
                "AI is not configured, or today's spending budget is exhausted - check Settings.",
            )
            return

        # The user may have selected a different lead while this generation was running in
        # the background - discard a result that no longer matches what's on screen rather
        # than overwriting whatever they've since switched to.
        if self._current_company is None or self._current_company.id != company.id:
            return

        subject, body = result
        self._subject_edit.setText(subject)
        self._body_edit.setPlainText(body)
        self._repo.save(company.id, contact_id, subject, body)
        self.refresh()

    def _on_save(self) -> None:
        company = self._current_company
        if company is None or company.id is None:
            return
        subject = self._subject_edit.text().strip()
        body = self._body_edit.toPlainText().strip()
        if not subject and not body:
            QMessageBox.information(self, "Nothing to save", "Write or generate a draft first.")
            return
        self._repo.save(company.id, self._contact_combo.currentData(), subject, body)
        self.refresh()
        QMessageBox.information(self, "Saved", "Draft saved.")

    def _on_copy(self) -> None:
        subject = self._subject_edit.text().strip()
        body = self._body_edit.toPlainText().strip()
        if not subject and not body:
            return
        QGuiApplication.clipboard().setText(f"Subject: {subject}\n\n{body}")

    def _on_delete(self) -> None:
        company = self._current_company
        if company is None or company.id is None:
            return
        reply = QMessageBox.question(self, "Delete draft", "Delete this email draft?")
        if reply == QMessageBox.StandardButton.Yes:
            self._repo.remove(company.id)
            self._subject_edit.clear()
            self._body_edit.clear()
            self.refresh()


class _LeadPickerDialog(QDialog):
    """Minimal modal picker over a list of search matches - same shape as
    ati.extensions.crm._LeadPickerDialog, kept module-local per this repo's naming
    conventions rather than exported/shared across extension modules."""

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
