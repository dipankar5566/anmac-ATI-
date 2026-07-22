"""Email-draft outreach extension: table ownership (schema created by the extension itself,
not data/schema.sql), EmailDraftRepository CRUD, cascade delete when a company is removed
from core, generate_draft()'s AI-call/cache behavior, and extension registration (sidebar
page only, no pipeline hook). Also a headless render of EmailDraftPage, since this is a new
GUI surface with no compiler check on its Qt wiring."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from unittest.mock import MagicMock  # noqa: E402

from ati.ai.cache import AiCache  # noqa: E402
from ati.core.db import DatabaseManager  # noqa: E402
from ati.core.models import AiSummary, Company, Contact  # noqa: E402
from ati.core.repository import CompanyRepository, ContactRepository  # noqa: E402
from ati.extensions.base import AppContext  # noqa: E402
from ati.extensions.email_draft import (  # noqa: E402
    EmailDraftExtension,
    EmailDraftRepository,
    generate_draft,
)


def _summary() -> AiSummary:
    return AiSummary(
        short_summary="Imports organic grains for retail distribution.",
        business_type="organic food distributor",
        what_they_import="millets, quinoa",
        why_buy_from_india="India offers competitive pricing on organic millets",
        risk_level="low",
        opportunity_level="high",
    )


def _add_company(db: DatabaseManager, *, score: float = 50.0, name: str = "Test Co", with_summary: bool = False) -> Company:
    company_repo = CompanyRepository(db)
    company = Company(
        name=name, normalized_name=name.lower(), country="Germany", lead_score=score,
        product_tags=["Organic Millets"],
        ai_summary_data=_summary() if with_summary else None,
    )
    company.id = company_repo.upsert(company)
    return company


def _mock_openai_client(chat_json_return):
    client = MagicMock()
    client.model = "gpt-4o-mini"  # bare MagicMock breaks SQLite binding when logged into ai_cache
    client.chat_json.return_value = chat_json_return
    return client


# -- EmailDraftRepository --------------------------------------------------------------


def test_ensure_schema_is_idempotent(db: DatabaseManager):
    repo = EmailDraftRepository(db)
    repo.ensure_schema()
    repo.ensure_schema()  # must not raise on a second call
    cols = {r[1] for r in db.connection.execute("PRAGMA table_info(email_drafts)")}
    assert {"company_id", "contact_id", "subject", "body"} <= cols


def test_save_creates_then_overwrites_on_repeat_company(db: DatabaseManager):
    repo = EmailDraftRepository(db)
    repo.ensure_schema()
    company = _add_company(db)

    first = repo.save(company.id, None, "Hello", "First draft body")
    assert repo.get_by_company_id(company.id).subject == "Hello"

    second = repo.save(company.id, None, "Hello again", "Regenerated body")
    assert first.created_at == second.created_at  # created_at preserved across overwrite
    record = repo.get_by_company_id(company.id)
    assert record.subject == "Hello again" and record.body == "Regenerated body"


def test_remove_deletes_the_record(db: DatabaseManager):
    repo = EmailDraftRepository(db)
    repo.ensure_schema()
    company = _add_company(db)
    repo.save(company.id, None, "Subj", "Body")
    repo.remove(company.id)
    assert repo.get_by_company_id(company.id) is None


def test_list_all_joins_company_fields(db: DatabaseManager):
    repo = EmailDraftRepository(db)
    repo.ensure_schema()
    a = _add_company(db, score=90, name="A Corp")
    b = _add_company(db, score=60, name="B Corp")
    repo.save(a.id, None, "Subj A", "Body A")
    repo.save(b.id, None, "Subj B", "Body B")

    records = repo.list_all()
    assert {r.company_name for r in records} == {"A Corp", "B Corp"}
    a_record = next(r for r in records if r.company_name == "A Corp")
    assert a_record.country == "Germany" and a_record.lead_score == 90


def test_deleting_the_company_cascades_to_the_draft(db: DatabaseManager):
    repo = EmailDraftRepository(db)
    repo.ensure_schema()
    company_repo = CompanyRepository(db)
    company = _add_company(db)
    repo.save(company.id, None, "Subj", "Body")
    assert repo.get_by_company_id(company.id) is not None

    company_repo.delete(company.id)
    assert repo.get_by_company_id(company.id) is None


# -- generate_draft ----------------------------------------------------------------------


def test_generate_draft_returns_none_without_an_ai_summary(db: DatabaseManager):
    company = _add_company(db, with_summary=False)
    client = _mock_openai_client({"subject": "x", "body": "y"})
    cache = AiCache(db)

    assert generate_draft(client, cache, company, None) is None
    client.chat_json.assert_not_called()


def test_generate_draft_returns_none_when_ai_call_fails(db: DatabaseManager):
    company = _add_company(db, with_summary=True)
    client = _mock_openai_client(None)  # unconfigured / budget exhausted / parse failure
    cache = AiCache(db)

    assert generate_draft(client, cache, company, None) is None


def test_generate_draft_calls_ai_and_caches_repeat_calls(db: DatabaseManager):
    company = _add_company(db, with_summary=True)
    client = _mock_openai_client({"subject": "Sourcing organic millets from India", "body": "Hello, ..."})
    cache = AiCache(db)

    first = generate_draft(client, cache, company, None)
    assert first == ("Sourcing organic millets from India", "Hello, ...")
    assert client.chat_json.call_count == 1

    second = generate_draft(client, cache, company, None)
    assert second == first
    assert client.chat_json.call_count == 1  # served from AiCache, not re-called


def test_generate_draft_personalizes_the_prompt_with_the_contact(db: DatabaseManager):
    company = _add_company(db, with_summary=True)
    ContactRepository(db).add_contact(
        company.id, Contact(name="Maria Schmidt", title="Procurement Manager", is_decision_maker=True)
    )
    contact = Contact(name="Maria Schmidt", title="Procurement Manager")
    client = _mock_openai_client({"subject": "Subj", "body": "Body"})
    cache = AiCache(db)

    generate_draft(client, cache, company, contact)
    prompt_arg = client.chat_json.call_args.args[2]
    assert "Maria Schmidt" in prompt_arg and "Procurement Manager" in prompt_arg


# -- Extension registration ---------------------------------------------------------------


def test_on_register_creates_schema_and_sidebar_page_only(db: DatabaseManager):
    registered_pages: list[str] = []
    registered_hooks: list[str] = []
    extension = EmailDraftExtension()
    context = AppContext(
        db=db, settings=None, pipeline_factory=lambda: None,
        register_sidebar_page=lambda label, factory: registered_pages.append(label),
        register_pipeline_hook=lambda name, callback: registered_hooks.append(name),
    )
    extension.on_register(context)

    assert registered_pages == ["Outreach"]
    assert registered_hooks == []  # no pipeline hook - generation is user-triggered only
    db.query("SELECT * FROM email_drafts")  # would raise sqlite3.OperationalError otherwise


# -- GUI --------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_email_draft_page_renders_and_lists_records(qapp, db: DatabaseManager):
    from ati.extensions.email_draft import EmailDraftPage

    repo = EmailDraftRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=80, name="Render Co", with_summary=True)
    repo.save(company.id, None, "Subj", "Body")

    page = EmailDraftPage(db, repo, CompanyRepository(db))
    page.show()
    qapp.processEvents()

    assert page._table.rowCount() == 1
    assert page._table.item(0, 0).text() == "Render Co"
    page.close()


def _wait_for_generation(page, qapp, timeout_s: float = 5.0) -> None:
    """Pumps the Qt event loop until the background generation QThread finishes and its
    queued `finished` signal has been delivered (page._thread is reset to None by
    _on_generate_finished). Polling with processEvents(), not QThread.wait(), because the
    worker's finished signal is only delivered to the GUI-thread slot once the GUI thread's
    own event loop runs - blocking on wait() here would just stall for the whole timeout."""
    import time

    deadline = time.monotonic() + timeout_s
    while page._thread is not None and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert page._thread is None, "background generation did not complete within the timeout"


def test_generate_runs_off_the_gui_thread_and_updates_table_selection(qapp, db: DatabaseManager):
    """Regression test for two bugs found in review:
    1. _on_generate() used to call generate_draft() (a blocking OpenAI HTTP call) directly
       on the GUI thread, freezing the whole app for the duration of the call.
    2. refresh() (called after a successful generate) re-sorts the drafts table by
       updated_at DESC without re-selecting the row that was just generated, so the
       highlight went stale/blank even though the detail panel was showing correct data.
    """
    from unittest.mock import MagicMock

    from ati.extensions import email_draft as ed_mod
    from ati.extensions.email_draft import EmailDraftPage

    repo = EmailDraftRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=80, name="Threaded Co", with_summary=True)

    page = EmailDraftPage(db, repo, CompanyRepository(db))
    page.show()
    page._load_company(company)
    qapp.processEvents()

    fake_client = MagicMock()
    fake_client.model = "gpt-4o-mini"
    fake_client.chat_json.return_value = {"subject": "Generated subject", "body": "Generated body"}
    original_build_ai_client = ed_mod._build_ai_client
    ed_mod._build_ai_client = lambda db_: (fake_client, AiCache(db_))
    try:
        page._on_generate()
        # The click must not have finished synchronously - a real background thread was started.
        assert page._thread is not None, "_on_generate() must run generate_draft() off the GUI thread"
        _wait_for_generation(page, qapp)
    finally:
        ed_mod._build_ai_client = original_build_ai_client

    assert page._subject_edit.text() == "Generated subject"
    assert page._body_edit.toPlainText() == "Generated body"
    assert repo.get_by_company_id(company.id).subject == "Generated subject"

    selected_rows = {i.row() for i in page._table.selectedItems()}
    assert selected_rows == {0}, "table selection highlight was not restored after refresh()"
    page.close()


def test_stale_generate_result_is_discarded_after_switching_leads(qapp, db: DatabaseManager):
    """Regression test: if the user selects a different lead while a background generation
    is still running, the result that eventually comes back must not overwrite whatever
    lead is now on screen."""
    import time
    from unittest.mock import MagicMock

    from ati.extensions import email_draft as ed_mod
    from ati.extensions.email_draft import EmailDraftPage

    repo = EmailDraftRepository(db)
    repo.ensure_schema()
    slow_company = _add_company(db, score=80, name="Slow Co", with_summary=True)
    other_company = _add_company(db, score=60, name="Other Co", with_summary=True)

    page = EmailDraftPage(db, repo, CompanyRepository(db))
    page.show()
    page._load_company(slow_company)
    qapp.processEvents()

    def _slow_chat_json(*_args, **_kwargs):
        time.sleep(0.3)
        return {"subject": "STALE SUBJECT", "body": "STALE BODY"}

    fake_client = MagicMock()
    fake_client.model = "gpt-4o-mini"
    fake_client.chat_json.side_effect = _slow_chat_json
    original_build_ai_client = ed_mod._build_ai_client
    ed_mod._build_ai_client = lambda db_: (fake_client, AiCache(db_))
    try:
        page._on_generate()
        page._load_company(other_company)  # switch leads while slow_company's generation is in flight
        qapp.processEvents()
        _wait_for_generation(page, qapp)
    finally:
        ed_mod._build_ai_client = original_build_ai_client

    assert page._subject_edit.text() != "STALE SUBJECT"
    assert repo.get_by_company_id(slow_company.id) is None, "stale result was persisted for the abandoned lead"
    page.close()


def test_picking_a_lead_via_search_leaves_it_selected_for_generate(qapp, db: DatabaseManager, monkeypatch):
    """Regression test (caught live, not by static review): _search_leads() calls
    _load_company() and then clearSelection() - clearSelection() fires
    itemSelectionChanged -> _on_row_selected(), whose empty-selection branch was recently
    changed to null out _current_company. That silently undid the _load_company() call one
    line above it, so clicking "Generate Draft" right after picking a lead from the search
    dialog bounced with "Search for and select a lead first." - the primary way to start
    drafting for any lead not already in the table was broken."""
    from ati.extensions import email_draft as ed_mod
    from ati.extensions.email_draft import EmailDraftPage

    repo = EmailDraftRepository(db)
    repo.ensure_schema()
    company = _add_company(db, score=50, name="Alturab Foodstuff Trading LLC", with_summary=True)
    # Reproduces the live screenshot exactly: the table already has existing drafts (rows),
    # and one is selected before the search - clearSelection() on an already-empty selection
    # is a Qt no-op that never fires itemSelectionChanged, so a table with nothing selected
    # yet does NOT reproduce this bug. A prior real selection is required to trigger it.
    existing = _add_company(db, score=79, name="Vasavi Aged Rice L.L.C.", with_summary=True)
    repo.save(existing.id, None, "Existing subject", "Existing body")

    class _FakeDialog:
        DialogCode = ed_mod._LeadPickerDialog.DialogCode

        def __init__(self, *_args, **_kwargs):
            self.selected_company_id = company.id

        def exec(self):
            return self.DialogCode.Accepted

    monkeypatch.setattr(ed_mod, "_LeadPickerDialog", _FakeDialog)

    page = EmailDraftPage(db, repo, CompanyRepository(db))
    page.show()
    qapp.processEvents()
    page._table.selectRow(0)  # simulate having a row selected before searching, like the live repro
    qapp.processEvents()
    assert page._table.selectedItems() != []

    page._search_box.setText("Alturab")
    page._search_leads()
    qapp.processEvents()

    assert page._current_company is not None and page._current_company.id == company.id
    assert page._table.selectedItems() == [], "no draft exists yet - no row should be highlighted"

    fake_client = MagicMock()
    fake_client.model = "gpt-4o-mini"
    fake_client.chat_json.return_value = {"subject": "s", "body": "b"}
    original_build_ai_client = ed_mod._build_ai_client
    ed_mod._build_ai_client = lambda db_: (fake_client, AiCache(db_))
    try:
        page._on_generate()
        assert page._thread is not None, (
            "Generate Draft did not start - _current_company was likely wiped by clearSelection()"
        )
        _wait_for_generation(page, qapp)
    finally:
        ed_mod._build_ai_client = original_build_ai_client

    assert page._subject_edit.text() == "s"
    page.close()
