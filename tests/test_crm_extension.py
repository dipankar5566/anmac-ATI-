"""CRM/pipeline-tracking extension: table ownership (schema created by the extension
itself, not data/schema.sql), CrmRepository CRUD, cascade delete when a company is removed
from core, auto-add threshold logic wired through the post_persist hook, extension
registration (sidebar page + hook attach), and the reminder-backed follow-up date
integration with ati.extensions.reminders (see that module's cross-visibility Stage column
for the other half of the integration). Also a headless render of PipelinePage, since this
is a new GUI surface with no compiler check on its Qt wiring."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QMessageBox  # noqa: E402

from ati.core.db import DatabaseManager  # noqa: E402
from ati.core.models import Company  # noqa: E402
from ati.core.repository import CompanyRepository, SettingsRepository  # noqa: E402
from ati.extensions.base import AppContext  # noqa: E402
from ati.extensions.crm import (  # noqa: E402
    CrmExtension,
    CrmRepository,
    PIPELINE_STAGES,
    _DEFAULT_AUTO_ADD_THRESHOLD,
    _SETTING_AUTO_ADD_ENABLED,
    _SETTING_AUTO_ADD_THRESHOLD,
    _SETTING_FOLLOWUP_MIGRATED,
)
from ati.extensions.reminders import ReminderRepository  # noqa: E402
from ati.orchestration.hooks import HOOK_POST_PERSIST, PipelineHooks  # noqa: E402


def _add_company(db: DatabaseManager, *, score: float = 50.0, name: str = "Test Co") -> Company:
    company_repo = CompanyRepository(db)
    company = Company(name=name, normalized_name=name.lower(), country="Germany", lead_score=score)
    company.id = company_repo.upsert(company)
    return company


def _reminder_repo(db: DatabaseManager) -> ReminderRepository:
    repo = ReminderRepository(db)
    repo.ensure_schema()
    return repo


# -- CrmRepository -------------------------------------------------------------------------


def test_ensure_schema_is_idempotent(db: DatabaseManager):
    repo = CrmRepository(db)
    repo.ensure_schema()
    repo.ensure_schema()  # must not raise on a second call
    cols = {r[1] for r in db.connection.execute("PRAGMA table_info(crm_pipeline)")}
    assert {"company_id", "stage", "notes", "follow_up_date"} <= cols


def test_add_or_get_is_idempotent(db: DatabaseManager):
    repo = CrmRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    first = repo.add_or_get(company.id)
    repo.update(company.id, stage="negotiating")
    second = repo.add_or_get(company.id)  # must not reset the stage back to 'new'
    assert first.stage == "new"
    assert second.stage == "negotiating"


def test_update_is_partial(db: DatabaseManager):
    """follow_up_date is no longer a CrmRepository.update() parameter - the Pipeline
    follow-up field is a live view onto ReminderRepository now, see
    test_pipeline_follow_up_date_round_trips_through_reminders below."""
    repo = CrmRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    repo.add_or_get(company.id)

    repo.update(company.id, stage="contacted", notes="called")
    record = repo.get_by_company_id(company.id)
    assert record.stage == "contacted" and record.notes == "called"

    repo.update(company.id, notes="left a voicemail")  # stage untouched
    record = repo.get_by_company_id(company.id)
    assert record.stage == "contacted" and record.notes == "left a voicemail"


def test_remove_deletes_the_record(db: DatabaseManager):
    repo = CrmRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    repo.add_or_get(company.id)
    repo.remove(company.id)
    assert repo.get_by_company_id(company.id) is None


def test_list_all_joins_company_fields_and_orders_by_updated_at(db: DatabaseManager):
    repo = CrmRepository(db)
    repo.ensure_schema()
    a = _add_company(db, score=90, name="A Corp")
    b = _add_company(db, score=60, name="B Corp")
    repo.add_or_get(a.id)
    repo.add_or_get(b.id)
    repo.update(b.id, notes="touched most recently")  # bumps b's updated_at

    records = repo.list_all()
    assert {r.company_name for r in records} == {"A Corp", "B Corp"}
    a_record = next(r for r in records if r.company_name == "A Corp")
    assert a_record.country == "Germany" and a_record.lead_score == 90
    assert records[0].company_name == "B Corp"  # most recently updated sorts first


def test_deleting_the_company_cascades_to_the_pipeline_record(db: DatabaseManager):
    repo = CrmRepository(db)
    repo.ensure_schema()
    company_repo = CompanyRepository(db)
    company = _add_company(db)
    repo.add_or_get(company.id)
    assert repo.get_by_company_id(company.id) is not None

    company_repo.delete(company.id)
    assert repo.get_by_company_id(company.id) is None


# -- Auto-add via the post_persist hook --------------------------------------------------


def _register_crm(db: DatabaseManager, hooks: PipelineHooks) -> CrmExtension:
    extension = CrmExtension()
    context = AppContext(
        db=db, settings=None, pipeline_factory=lambda: None,
        register_sidebar_page=lambda label, factory: None,
        register_pipeline_hook=hooks.add_hook,
    )
    extension.on_register(context)
    return extension


def test_high_scoring_company_is_auto_added_on_persist(db: DatabaseManager):
    hooks = PipelineHooks()
    _register_crm(db, hooks)
    company = _add_company(db, score=_DEFAULT_AUTO_ADD_THRESHOLD + 5)
    hooks.run(HOOK_POST_PERSIST, company)
    assert CrmRepository(db).get_by_company_id(company.id) is not None


def test_low_scoring_company_is_not_auto_added(db: DatabaseManager):
    hooks = PipelineHooks()
    _register_crm(db, hooks)
    company = _add_company(db, score=_DEFAULT_AUTO_ADD_THRESHOLD - 5)
    hooks.run(HOOK_POST_PERSIST, company)
    assert CrmRepository(db).get_by_company_id(company.id) is None


def test_auto_add_respects_the_enabled_toggle(db: DatabaseManager):
    hooks = PipelineHooks()
    SettingsRepository(db).set(_SETTING_AUTO_ADD_ENABLED, False)
    _register_crm(db, hooks)
    company = _add_company(db, score=99)
    hooks.run(HOOK_POST_PERSIST, company)
    assert CrmRepository(db).get_by_company_id(company.id) is None


def test_auto_add_respects_a_custom_threshold(db: DatabaseManager):
    hooks = PipelineHooks()
    SettingsRepository(db).set(_SETTING_AUTO_ADD_THRESHOLD, 95.0)
    _register_crm(db, hooks)
    just_under = _add_company(db, score=90, name="Under")
    just_over = _add_company(db, score=96, name="Over")
    hooks.run(HOOK_POST_PERSIST, just_under)
    hooks.run(HOOK_POST_PERSIST, just_over)
    repo = CrmRepository(db)
    assert repo.get_by_company_id(just_under.id) is None
    assert repo.get_by_company_id(just_over.id) is not None


# -- Extension registration ---------------------------------------------------------------


def test_on_register_creates_schema_hook_and_sidebar_page(db: DatabaseManager):
    hooks = PipelineHooks()
    registered_pages: list[str] = []
    extension = CrmExtension()
    context = AppContext(
        db=db, settings=None, pipeline_factory=lambda: None,
        register_sidebar_page=lambda label, factory: registered_pages.append(label),
        register_pipeline_hook=hooks.add_hook,
    )
    extension.on_register(context)

    assert registered_pages == ["Pipeline"]
    assert hooks._callbacks[HOOK_POST_PERSIST]  # a callback was attached
    # Schema exists and is queryable now (would raise sqlite3.OperationalError otherwise).
    db.query("SELECT * FROM crm_pipeline")


def test_pipeline_stages_include_the_requested_lifecycle():
    assert PIPELINE_STAGES == ["new", "contacted", "replied", "negotiating", "won", "lost"]


# -- GUI --------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_pipeline_page_renders_and_lists_records(qapp, db: DatabaseManager):
    from ati.extensions.crm import PipelinePage

    repo = CrmRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=80, name="Render Co")
    repo.add_or_get(company.id)

    page = PipelinePage(repo, CompanyRepository(db), SettingsRepository(db), _reminder_repo(db))
    page.show()
    qapp.processEvents()

    assert page._table.rowCount() == 1
    assert page._table.item(0, 0).text() == "Render Co"
    page.close()


def test_selection_survives_save_instead_of_being_cleared(qapp, db: DatabaseManager, monkeypatch):
    """Regression test: refresh() (called at the end of _save_detail()) used to
    unconditionally clear the selection, so clicking Save immediately kicked the user out
    of the record they were just editing - see PipelinePage.refresh()."""
    from ati.extensions.crm import PipelinePage

    # _save_detail() shows a real QMessageBox.information() on success; its exec() would
    # hang forever under the offscreen test platform (no user to click OK), so stub it.
    monkeypatch.setattr(
        "ati.extensions.crm.QMessageBox.information", lambda *a, **k: QMessageBox.StandardButton.Ok
    )

    repo = CrmRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=80, name="Edited Co")
    repo.add_or_get(company.id)

    page = PipelinePage(repo, CompanyRepository(db), SettingsRepository(db), _reminder_repo(db))
    page.show()
    qapp.processEvents()

    page._table.selectRow(0)
    qapp.processEvents()
    assert page._selected_company_id == company.id

    page._notes_edit.setPlainText("left a voicemail")
    page._save_detail()
    qapp.processEvents()

    assert page._selected_company_id == company.id, "Save cleared the selection"
    assert page._notes_edit.isEnabled(), "detail panel was disabled after Save"
    assert page._notes_edit.toPlainText() == "left a voicemail"
    page.close()


def test_removing_the_selected_record_still_clears_selection(qapp, db: DatabaseManager):
    """The refresh()-preserves-selection fix must not break the case where the selected
    record was actually removed - it should still fall back to clearing the selection."""
    from ati.extensions.crm import PipelinePage

    repo = CrmRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=80, name="Removed Co")
    repo.add_or_get(company.id)

    page = PipelinePage(repo, CompanyRepository(db), SettingsRepository(db), _reminder_repo(db))
    page.show()
    qapp.processEvents()
    page._table.selectRow(0)
    qapp.processEvents()

    repo.remove(company.id)
    page.refresh()
    qapp.processEvents()

    assert page._table.rowCount() == 0
    assert page._selected_company_id is None
    assert not page._notes_edit.isEnabled()
    page.close()


# -- Reminders integration ("wire Pipeline and Reminders together") ----------------------


def test_pipeline_follow_up_date_round_trips_through_reminders(qapp, db: DatabaseManager, monkeypatch):
    """The Pipeline follow-up field is a live view onto
    ReminderRepository.get_earliest_pending()/set_or_create_earliest(), not a separate date
    owned by crm_pipeline - setting/clearing it from the Pipeline page must actually create/
    complete a lead_reminders row, not just a local UI field."""
    from ati.extensions.crm import PipelinePage
    from PySide6.QtCore import QDate

    monkeypatch.setattr(
        "ati.extensions.crm.QMessageBox.information", lambda *a, **k: QMessageBox.StandardButton.Ok
    )

    repo = CrmRepository(db)
    repo.ensure_schema()
    reminder_repo = _reminder_repo(db)
    company = _add_company(db, score=80, name="Followup Co")
    repo.add_or_get(company.id)

    page = PipelinePage(repo, CompanyRepository(db), SettingsRepository(db), reminder_repo)
    page.show()
    qapp.processEvents()
    page._table.selectRow(0)
    qapp.processEvents()

    page._follow_up_clear.setChecked(False)
    page._follow_up_edit.setDate(QDate(2026, 8, 15))
    page._save_detail()
    qapp.processEvents()

    reminder = reminder_repo.get_earliest_pending(company.id)
    assert reminder is not None and reminder.due_date == "2026-08-15"
    # The table's own Follow-up column reads from the same place.
    assert page._table.item(0, 4).text() == "2026-08-15"

    # Clearing it on the Pipeline page marks the reminder completed, not deleted.
    page._follow_up_clear.setChecked(True)
    page._save_detail()
    qapp.processEvents()
    assert reminder_repo.get_earliest_pending(company.id) is None
    assert reminder_repo.get_by_id(reminder.id).completed is True
    # The detail panel's own checkbox must reflect this too - not just the repository/table.
    # Regression: refresh()'s reselect-the-same-row path used to rely on QTableWidget.
    # selectRow() re-firing itemSelectionChanged, but Qt no-ops a redundant selection of an
    # already-selected row (confirmed live via the Reminders<->Pipeline wiring), so the
    # detail panel silently kept showing stale data whenever the selected row's index didn't
    # change across a refresh() - exactly this save-then-clear sequence, where the row stays
    # at index 0 both times.
    assert page._follow_up_clear.isChecked() is True, "detail panel checkbox went stale after Save"
    page.close()


def test_pipeline_detail_panel_reflects_reminder_changes_made_on_the_reminders_page(
    qapp, db: DatabaseManager,
):
    """Regression test: a change made through ReminderRepository directly (standing in for
    the Reminders page, in a different QWidget instance) must be visible on the Pipeline
    page's detail panel after refresh(), even though the selected row's index doesn't
    change. Caught live: refresh()'s selectRow(restored_row) call is a Qt no-op when that
    row was already selected, so it never re-triggered _on_row_selected()."""
    from ati.extensions.crm import PipelinePage

    repo = CrmRepository(db)
    repo.ensure_schema()
    reminder_repo = _reminder_repo(db)
    company = _add_company(db, score=80, name="Cross-Page Co")
    repo.add_or_get(company.id)
    reminder_repo.set_or_create_earliest(company.id, "2026-08-15", "Pipeline follow-up")

    page = PipelinePage(repo, CompanyRepository(db), SettingsRepository(db), reminder_repo)
    page.show()
    qapp.processEvents()
    page._table.selectRow(0)
    qapp.processEvents()
    assert page._follow_up_edit.date().toString("yyyy-MM-dd") == "2026-08-15"

    # Simulate the Reminders page marking that same reminder completed, independently of
    # this PipelinePage instance.
    reminder_repo.set_or_create_earliest(company.id, None)

    page.refresh()  # same row (index 0) stays selected the whole time
    qapp.processEvents()

    assert page._follow_up_clear.isChecked() is True, "Pipeline's detail panel didn't pick up the external change"
    page.close()


def test_legacy_follow_up_date_is_migrated_once_on_register(db: DatabaseManager):
    """One-time backfill: a pre-existing crm_pipeline.follow_up_date (from before this
    integration existed) becomes a lead_reminders row the first time CrmExtension registers,
    and is never re-migrated/duplicated on a later app restart."""
    hooks = PipelineHooks()
    repo = CrmRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=50, name="Legacy Co")
    repo.add_or_get(company.id)
    # Simulate old data written before this session's integration existed.
    db.execute("UPDATE crm_pipeline SET follow_up_date = ? WHERE company_id = ?", ("2026-08-01", company.id))

    _register_crm(db, hooks)
    reminder_repo = _reminder_repo(db)
    migrated = reminder_repo.get_earliest_pending(company.id)
    assert migrated is not None and migrated.due_date == "2026-08-01"
    assert SettingsRepository(db).get(_SETTING_FOLLOWUP_MIGRATED, False) is True

    # Registering again (e.g. a second app launch) must not duplicate it.
    _register_crm(db, hooks)
    assert len(reminder_repo.list_all()) == 1


def test_backfill_does_not_clobber_an_existing_pending_reminder(db: DatabaseManager):
    """If a company already has a pending reminder (e.g. auto-suggested) by the time the
    backfill runs, the legacy follow_up_date must not overwrite it."""
    hooks = PipelineHooks()
    repo = CrmRepository(db)
    repo.ensure_schema()
    reminder_repo = _reminder_repo(db)
    company = _add_company(db, score=50, name="Already Has One")
    repo.add_or_get(company.id)
    db.execute("UPDATE crm_pipeline SET follow_up_date = ? WHERE company_id = ?", ("2026-08-01", company.id))
    reminder_repo.add(company.id, "2026-07-01", "Existing reminder")

    _register_crm(db, hooks)

    assert len(reminder_repo.list_all()) == 1
    assert reminder_repo.get_earliest_pending(company.id).due_date == "2026-07-01"


def test_crm_registers_cleanly_even_if_reminders_table_does_not_exist_yet(db: DatabaseManager):
    """Registration-order independence: CrmExtension must not assume
    ati.extensions.reminders has already registered (and created lead_reminders) first -
    ExtensionRegistry's discovery order isn't guaranteed."""
    hooks = PipelineHooks()
    assert db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='lead_reminders'"
    ) is None
    _register_crm(db, hooks)  # must not raise
    assert db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='lead_reminders'"
    ) is not None
