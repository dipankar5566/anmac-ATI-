"""Calendar/follow-up reminders extension: table ownership (schema created by the
extension itself, not data/schema.sql), ReminderRepository CRUD (including the
multiple-reminders-per-company shape, unlike CRM/email-draft's one-per-company), cascade
delete when a company is removed from core, auto-suggest threshold logic wired through the
post_persist hook, and extension registration (sidebar page + hook attach). Also a headless
render of ReminderPage, including the exact search-picker-with-a-prior-selection regression
shape that was found live in ati.extensions.email_draft - built and tested for here from the
start rather than after being caught again."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QMessageBox  # noqa: E402

from ati.core.db import DatabaseManager  # noqa: E402
from ati.core.models import Company  # noqa: E402
from ati.core.repository import CompanyRepository, SettingsRepository  # noqa: E402
from ati.extensions.base import AppContext  # noqa: E402
from ati.extensions.reminders import (  # noqa: E402
    ReminderExtension,
    ReminderRepository,
    _DEFAULT_AUTO_SUGGEST_THRESHOLD,
    _SETTING_AUTO_SUGGEST_DAYS_AHEAD,
    _SETTING_AUTO_SUGGEST_ENABLED,
    _SETTING_AUTO_SUGGEST_THRESHOLD,
)
from ati.extensions.crm import CrmRepository  # noqa: E402
from ati.orchestration.hooks import HOOK_POST_PERSIST, PipelineHooks  # noqa: E402


def _add_company(db: DatabaseManager, *, score: float = 50.0, name: str = "Test Co") -> Company:
    company_repo = CompanyRepository(db)
    company = Company(name=name, normalized_name=name.lower(), country="Germany", lead_score=score)
    company.id = company_repo.upsert(company)
    return company


def _crm_repo(db: DatabaseManager) -> CrmRepository:
    repo = CrmRepository(db)
    repo.ensure_schema()
    return repo


# -- ReminderRepository ------------------------------------------------------------------


def test_ensure_schema_is_idempotent(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    repo.ensure_schema()  # must not raise on a second call
    cols = {r[1] for r in db.connection.execute("PRAGMA table_info(lead_reminders)")}
    assert {"company_id", "due_date", "note", "completed"} <= cols


def test_add_allows_multiple_reminders_per_company(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)

    first = repo.add(company.id, "2026-08-01", "First follow-up")
    second = repo.add(company.id, "2026-09-01", "Second follow-up")

    assert first.id != second.id
    records = repo.list_all()
    assert {r.id for r in records} == {first.id, second.id}


def test_update_is_partial(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    reminder = repo.add(company.id, "2026-08-01", "Call them")

    repo.update(reminder.id, note="Call them back")
    record = repo.get_by_id(reminder.id)
    assert record.due_date == "2026-08-01" and record.note == "Call them back" and record.completed is False

    repo.update(reminder.id, completed=True)
    record = repo.get_by_id(reminder.id)
    assert record.completed is True and record.note == "Call them back"  # note untouched


def test_remove_deletes_the_record(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    reminder = repo.add(company.id, "2026-08-01")
    repo.remove(reminder.id)
    assert repo.get_by_id(reminder.id) is None


def test_has_pending_for_company(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    assert repo.has_pending_for_company(company.id) is False

    reminder = repo.add(company.id, "2026-08-01")
    assert repo.has_pending_for_company(company.id) is True

    repo.update(reminder.id, completed=True)
    assert repo.has_pending_for_company(company.id) is False


def test_list_all_orders_pending_first_by_due_date_and_filters_completed(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    a = _add_company(db, name="A Corp")
    b = _add_company(db, name="B Corp")

    soonest = repo.add(a.id, "2026-08-01", "Soonest")
    later = repo.add(b.id, "2026-09-01", "Later")
    done = repo.add(a.id, "2026-07-01", "Already handled")
    repo.update(done.id, completed=True)

    pending_only = repo.list_all()
    assert [r.id for r in pending_only] == [soonest.id, later.id]

    everything = repo.list_all(include_completed=True)
    assert done.id in {r.id for r in everything}


def test_deleting_the_company_cascades_to_its_reminders(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company_repo = CompanyRepository(db)
    company = _add_company(db)
    repo.add(company.id, "2026-08-01")
    repo.add(company.id, "2026-09-01")
    assert len(repo.list_all()) == 2

    company_repo.delete(company.id)
    assert repo.list_all() == []


# -- get_earliest_pending / set_or_create_earliest (Pipeline integration) ----------------


def test_get_earliest_pending_returns_the_soonest_due_pending_reminder(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    later = repo.add(company.id, "2026-09-01", "Later")
    soonest = repo.add(company.id, "2026-08-01", "Soonest")
    done_earlier = repo.add(company.id, "2026-07-01", "Done already")
    repo.update(done_earlier.id, completed=True)

    result = repo.get_earliest_pending(company.id)
    assert result.id == soonest.id
    assert repo.get_earliest_pending(company.id).id != later.id


def test_get_earliest_pending_returns_none_when_nothing_pending(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    assert repo.get_earliest_pending(company.id) is None


def test_set_or_create_earliest_creates_when_none_exists(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)

    repo.set_or_create_earliest(company.id, "2026-08-15", "Pipeline follow-up")

    record = repo.get_earliest_pending(company.id)
    assert record is not None and record.due_date == "2026-08-15" and record.note == "Pipeline follow-up"


def test_set_or_create_earliest_updates_in_place_preserving_note(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    reminder = repo.add(company.id, "2026-08-01", "My own custom note")

    repo.set_or_create_earliest(company.id, "2026-08-20", "Pipeline follow-up")

    record = repo.get_by_id(reminder.id)
    assert record.due_date == "2026-08-20"
    assert record.note == "My own custom note", "must not clobber an existing note with the generic default"
    assert len(repo.list_all()) == 1, "must update in place, not create a second reminder"


def test_set_or_create_earliest_none_marks_it_completed_not_deleted(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    reminder = repo.add(company.id, "2026-08-01", "Some note")

    repo.set_or_create_earliest(company.id, None)

    assert repo.get_earliest_pending(company.id) is None
    assert repo.get_by_id(reminder.id) is not None, "should be marked completed, not deleted"
    assert repo.get_by_id(reminder.id).completed is True


def test_set_or_create_earliest_none_is_a_no_op_when_nothing_pending(db: DatabaseManager):
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    repo.set_or_create_earliest(company.id, None)  # must not raise
    assert repo.list_all(include_completed=True) == []


# -- Auto-suggest via the post_persist hook ------------------------------------------------


def _register_reminders(db: DatabaseManager, hooks: PipelineHooks) -> ReminderExtension:
    extension = ReminderExtension()
    context = AppContext(
        db=db, settings=None, pipeline_factory=lambda: None,
        register_sidebar_page=lambda label, factory: None,
        register_pipeline_hook=hooks.add_hook,
    )
    extension.on_register(context)
    return extension


def test_high_scoring_company_gets_auto_suggested_reminder(db: DatabaseManager):
    hooks = PipelineHooks()
    _register_reminders(db, hooks)
    company = _add_company(db, score=_DEFAULT_AUTO_SUGGEST_THRESHOLD + 5)
    hooks.run(HOOK_POST_PERSIST, company)
    assert ReminderRepository(db).has_pending_for_company(company.id) is True


def test_low_scoring_company_is_not_auto_suggested(db: DatabaseManager):
    hooks = PipelineHooks()
    _register_reminders(db, hooks)
    company = _add_company(db, score=_DEFAULT_AUTO_SUGGEST_THRESHOLD - 5)
    hooks.run(HOOK_POST_PERSIST, company)
    assert ReminderRepository(db).has_pending_for_company(company.id) is False


def test_auto_suggest_respects_the_enabled_toggle(db: DatabaseManager):
    hooks = PipelineHooks()
    SettingsRepository(db).set(_SETTING_AUTO_SUGGEST_ENABLED, False)
    _register_reminders(db, hooks)
    company = _add_company(db, score=99)
    hooks.run(HOOK_POST_PERSIST, company)
    assert ReminderRepository(db).has_pending_for_company(company.id) is False


def test_auto_suggest_respects_a_custom_threshold(db: DatabaseManager):
    hooks = PipelineHooks()
    SettingsRepository(db).set(_SETTING_AUTO_SUGGEST_THRESHOLD, 95.0)
    _register_reminders(db, hooks)
    just_under = _add_company(db, score=90, name="Under")
    just_over = _add_company(db, score=96, name="Over")
    hooks.run(HOOK_POST_PERSIST, just_under)
    hooks.run(HOOK_POST_PERSIST, just_over)
    repo = ReminderRepository(db)
    assert repo.has_pending_for_company(just_under.id) is False
    assert repo.has_pending_for_company(just_over.id) is True


def test_auto_suggest_skips_when_a_pending_reminder_already_exists(db: DatabaseManager):
    hooks = PipelineHooks()
    _register_reminders(db, hooks)
    company = _add_company(db, score=90)
    hooks.run(HOOK_POST_PERSIST, company)  # first auto-suggest
    hooks.run(HOOK_POST_PERSIST, company)  # lead resurfaces in a later search
    assert len(ReminderRepository(db).list_all()) == 1, "should not create a duplicate reminder"


def test_auto_suggest_uses_the_configured_days_ahead(db: DatabaseManager):
    import datetime as dt

    hooks = PipelineHooks()
    SettingsRepository(db).set(_SETTING_AUTO_SUGGEST_DAYS_AHEAD, 3)
    _register_reminders(db, hooks)
    company = _add_company(db, score=90)
    hooks.run(HOOK_POST_PERSIST, company)

    record = ReminderRepository(db).list_all()[0]
    expected = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3)).strftime("%Y-%m-%d")
    assert record.due_date == expected


# -- Extension registration ---------------------------------------------------------------


def test_on_register_creates_schema_hook_and_sidebar_page(db: DatabaseManager):
    hooks = PipelineHooks()
    registered_pages: list[str] = []
    extension = ReminderExtension()
    context = AppContext(
        db=db, settings=None, pipeline_factory=lambda: None,
        register_sidebar_page=lambda label, factory: registered_pages.append(label),
        register_pipeline_hook=hooks.add_hook,
    )
    extension.on_register(context)

    assert registered_pages == ["Reminders"]
    assert hooks._callbacks[HOOK_POST_PERSIST]  # a callback was attached
    db.query("SELECT * FROM lead_reminders")  # would raise sqlite3.OperationalError otherwise


# -- GUI --------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _stub_message_boxes(monkeypatch):
    """_on_save()/_on_delete() show real modal QMessageBoxes on success/confirm - exec()
    would hang forever under the offscreen test platform (no user to click it)."""
    monkeypatch.setattr(
        "ati.extensions.reminders.QMessageBox.information", lambda *a, **k: QMessageBox.StandardButton.Ok
    )
    monkeypatch.setattr(
        "ati.extensions.reminders.QMessageBox.question", lambda *a, **k: QMessageBox.StandardButton.Yes
    )


def test_reminder_page_renders_and_lists_records(qapp, db: DatabaseManager):
    from ati.extensions.reminders import ReminderPage

    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=80, name="Render Co")
    repo.add(company.id, "2026-08-01", "Follow up")

    page = ReminderPage(repo, CompanyRepository(db), SettingsRepository(db), _crm_repo(db))
    page.show()
    qapp.processEvents()

    assert page._table.rowCount() == 1
    assert page._table.item(0, 0).text() == "Render Co"
    page.close()


def test_selection_survives_save_instead_of_being_cleared(qapp, db: DatabaseManager, monkeypatch):
    """Regression pattern from ati.extensions.crm.PipelinePage and
    ati.extensions.email_draft.EmailDraftPage: refresh() must not unconditionally clear the
    selection, or clicking Save immediately kicks the user out of the record just edited."""
    from ati.extensions.reminders import ReminderPage

    _stub_message_boxes(monkeypatch)
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=80, name="Edited Co")
    reminder = repo.add(company.id, "2026-08-01", "Original note")

    page = ReminderPage(repo, CompanyRepository(db), SettingsRepository(db), _crm_repo(db))
    page.show()
    qapp.processEvents()
    page._table.selectRow(0)
    qapp.processEvents()
    assert page._selected_reminder_id == reminder.id

    page._note_edit.setPlainText("Updated note")
    page._on_save()
    qapp.processEvents()

    assert page._selected_reminder_id == reminder.id, "Save cleared the selection"
    assert page._note_edit.isEnabled(), "detail panel was disabled after Save"
    assert page._note_edit.toPlainText() == "Updated note"
    page.close()


def test_marking_done_removes_it_from_the_default_view(qapp, db: DatabaseManager, monkeypatch):
    from ati.extensions.reminders import ReminderPage

    _stub_message_boxes(monkeypatch)
    repo = ReminderRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=80, name="Done Co")
    repo.add(company.id, "2026-08-01", "Follow up")

    page = ReminderPage(repo, CompanyRepository(db), SettingsRepository(db), _crm_repo(db))
    page.show()
    qapp.processEvents()
    page._table.selectRow(0)
    qapp.processEvents()

    page._on_toggle_done()
    qapp.processEvents()

    assert page._table.rowCount() == 0, "completed reminder should drop out of the default (pending-only) view"
    assert page._selected_reminder_id is None
    assert not page._note_edit.isEnabled()
    page.close()


def test_picking_a_lead_via_search_while_a_row_is_already_selected_lets_you_save_a_new_reminder(
    qapp, db: DatabaseManager, monkeypatch,
):
    """The exact regression shape caught live in ati.extensions.email_draft: a table with an
    existing row already selected, then searching for and picking a *different* lead must
    leave that lead loaded (not silently wiped by the clearSelection() call that avoids
    showing a stale highlight) so the primary add-a-reminder action actually works."""
    from ati.extensions import reminders as reminders_mod
    from ati.extensions.reminders import ReminderPage

    _stub_message_boxes(monkeypatch)
    repo = ReminderRepository(db)
    repo.ensure_schema()
    existing = _add_company(db, score=79, name="Vasavi Aged Rice L.L.C.")
    repo.add(existing.id, "2026-08-01", "Existing reminder")
    new_company = _add_company(db, score=50, name="Alturab Foodstuff Trading LLC")

    class _FakeDialog:
        DialogCode = reminders_mod._LeadPickerDialog.DialogCode

        def __init__(self, *_args, **_kwargs):
            self.selected_company_id = new_company.id

        def exec(self):
            return self.DialogCode.Accepted

    monkeypatch.setattr(reminders_mod, "_LeadPickerDialog", _FakeDialog)

    page = ReminderPage(repo, CompanyRepository(db), SettingsRepository(db), _crm_repo(db))
    page.show()
    qapp.processEvents()
    page._table.selectRow(0)  # a row is already selected before searching, like the live repro
    qapp.processEvents()
    assert page._table.selectedItems() != []

    page._search_box.setText("Alturab")
    page._search_leads()
    qapp.processEvents()

    assert page._pending_company is not None and page._pending_company.id == new_company.id, (
        "the picked lead was wiped by clearSelection() firing _on_row_selected()"
    )
    assert page._table.selectedItems() == [], "no stale row should stay highlighted for a not-yet-saved reminder"

    page._note_edit.setPlainText("New reminder note")
    page._on_save()
    qapp.processEvents()

    saved = repo.list_all()
    assert any(r.company_id == new_company.id and r.note == "New reminder note" for r in saved)
    page.close()


def test_marking_done_clears_both_table_highlight_and_detail_panel_content(
    qapp, db: DatabaseManager, monkeypatch,
):
    """Regression test caught live via screenshot: refresh()'s "selection no longer in the
    filtered list" fallback used to only disable the detail widgets, without clearing the
    QTableWidget's own selection state or the widgets' text. Marking a reminder Done (which
    hides it from the default pending-only view) reshuffled the table so a *different* row
    ended up visually highlighted, while the detail panel kept showing the just-hidden
    reminder's stale due date/note - a state desync between what's highlighted and what's
    displayed, both wrong at once."""
    from ati.extensions.reminders import ReminderPage

    _stub_message_boxes(monkeypatch)
    repo = ReminderRepository(db)
    repo.ensure_schema()
    # Two reminders so a different row occupies index 0 after the selected one is hidden.
    soon = _add_company(db, score=80, name="Soon Co")
    later = _add_company(db, score=80, name="Later Co")
    soon_reminder = repo.add(soon.id, "2026-08-01", "Due soon")
    repo.add(later.id, "2026-09-01", "Due later")

    page = ReminderPage(repo, CompanyRepository(db), SettingsRepository(db), _crm_repo(db))
    page.show()
    qapp.processEvents()
    page._table.selectRow(0)  # "Soon Co" sorts first (earliest due_date)
    qapp.processEvents()
    assert page._selected_reminder_id == soon_reminder.id

    page._on_toggle_done()
    qapp.processEvents()

    assert page._table.selectedItems() == [], "a different row was left stale-highlighted"
    assert page._selected_reminder is None
    assert page._note_edit.toPlainText() == "", "detail panel kept showing the hidden reminder's stale content"
    assert page._due_date_edit.isEnabled() is False
    page.close()


# -- CRM integration ("wire Pipeline and Reminders together") ----------------------------


def test_stage_column_shows_the_crm_pipeline_stage(qapp, db: DatabaseManager):
    from ati.extensions.reminders import _COLUMNS as reminder_columns
    from ati.extensions.reminders import ReminderPage

    repo = ReminderRepository(db)
    repo.ensure_schema()
    crm_repo = _crm_repo(db)

    in_pipeline = _add_company(db, score=80, name="In Pipeline Co")
    crm_repo.add_or_get(in_pipeline.id)
    crm_repo.update(in_pipeline.id, stage="negotiating")
    repo.add(in_pipeline.id, "2026-08-01", "Follow up")

    not_in_pipeline = _add_company(db, score=50, name="Not In Pipeline Co")
    repo.add(not_in_pipeline.id, "2026-08-05", "Follow up")

    page = ReminderPage(repo, CompanyRepository(db), SettingsRepository(db), crm_repo)
    page.show()
    qapp.processEvents()

    stage_col = reminder_columns.index("Stage")
    rows_by_company = {
        page._table.item(r, 0).text(): page._table.item(r, stage_col).text()
        for r in range(page._table.rowCount())
    }
    assert rows_by_company["In Pipeline Co"] == "Negotiating"
    assert rows_by_company["Not In Pipeline Co"] == "-"
    page.close()


def test_reminders_registers_cleanly_even_if_crm_table_does_not_exist_yet(db: DatabaseManager):
    """Registration-order independence, the other direction from
    test_crm_extension.py::test_crm_registers_cleanly_even_if_reminders_table_does_not_exist_yet."""
    hooks = PipelineHooks()
    assert db.query_one("SELECT name FROM sqlite_master WHERE type='table' AND name='crm_pipeline'") is None
    _register_reminders(db, hooks)  # must not raise
    assert db.query_one("SELECT name FROM sqlite_master WHERE type='table' AND name='crm_pipeline'") is not None
