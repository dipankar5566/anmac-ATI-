"""Contact-enrichment behavior added to raise usable-contact yield: role-based inbox
tiering, phone/WhatsApp channel capture, the Company.is_reachable signal, and persistence
of the new whatsapp field (including the migration that backfills the column onto a
database created before it existed). No network or AI calls - _populate_contacts_from_text
is the free regex-first path.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ati.core.db import DatabaseManager
from ati.core.models import Company, Contact
from ati.core.repository import ContactRepository
from ati.orchestration.search_pipeline import SearchPipeline


def _populate(text: str, region: str | None = None) -> Company:
    company = Company(name="Test Co")
    SearchPipeline._populate_contacts_from_text(company, text, "https://buyer.de/contact", region)
    return company


def test_role_inboxes_added_best_channel_first_when_no_named_contact():
    company = _populate("Get in touch: info@buyer.de or purchasing@buyer.de")
    emails = [c.email for c in company.contacts]
    assert "purchasing@buyer.de" in emails and "info@buyer.de" in emails
    # Purchasing inbox is more actionable than a generic info@, so it comes first.
    assert emails.index("purchasing@buyer.de") < emails.index("info@buyer.de")
    purchasing = next(c for c in company.contacts if c.email == "purchasing@buyer.de")
    assert purchasing.title == "Purchasing inbox"


def test_role_inboxes_surface_alongside_a_named_decision_maker():
    company = _populate(
        "Anna Berg, Procurement Manager. Reach the team at purchasing@buyer.de or info@buyer.de"
    )
    # The named decision-maker is captured...
    assert any(c.name == "Anna Berg" and c.title == "Procurement Manager" for c in company.contacts)
    # ...and the role inboxes are kept as separate, usable contacts (not attributed to her).
    role_emails = {c.email for c in company.contacts if c.email}
    assert {"purchasing@buyer.de", "info@buyer.de"} <= role_emails
    anna = next(c for c in company.contacts if c.name == "Anna Berg")
    assert anna.email is None  # two candidate emails => none misattributed to the person


def test_whatsapp_number_is_captured_as_a_channel():
    company = _populate("Contact info@buyer.de - WhatsApp us on https://wa.me/4915112345678")
    assert any(c.whatsapp == "+4915112345678" for c in company.contacts)


def test_phone_only_page_still_yields_a_reachable_contact():
    company = _populate("Call our sourcing desk on +49 40 12345678", region="DE")
    assert company.is_reachable
    assert any(c.phone for c in company.contacts)


def test_is_reachable_false_when_only_a_name_is_known():
    company = Company(name="Nameless Co", contacts=[Contact(name="Jane Doe")])
    assert company.is_reachable is False


def test_contact_repository_roundtrips_whatsapp(db: DatabaseManager):
    from ati.core.repository import CompanyRepository

    company_id = CompanyRepository(db).upsert(Company(name="WA Co", normalized_name="wa co"))
    repo = ContactRepository(db)
    repo.add_contact(company_id, Contact(email="info@wa.de", whatsapp="+4915112345678"))
    loaded = repo.list_for_company(company_id)
    assert loaded[0].whatsapp == "+4915112345678"


def test_replace_all_for_company_persists_whatsapp(db: DatabaseManager):
    # This is the path the pipeline actually uses to persist a company's contacts, so its
    # column/placeholder/param counts must line up with the whatsapp column (a mismatch
    # here surfaced live as "Incorrect number of bindings supplied").
    from ati.core.repository import CompanyRepository

    company_id = CompanyRepository(db).upsert(Company(name="WA Co", normalized_name="wa co"))
    repo = ContactRepository(db)
    repo.replace_all_for_company(
        company_id,
        [Contact(name="Ana Buyer", title="Purchasing inbox", phone="+441234567890",
                 whatsapp="+4915112345678", email="purchasing@wa.de")],
    )
    loaded = repo.list_for_company(company_id)
    assert loaded[0].whatsapp == "+4915112345678"
    assert loaded[0].phone == "+441234567890"
    assert loaded[0].email == "purchasing@wa.de"


def test_migration_backfills_whatsapp_column_on_legacy_db(tmp_path: Path):
    # Simulate a database created before the whatsapp column existed: a contacts table
    # without it. _apply_migrations must add the column idempotently rather than leaving
    # the app unable to read/write contacts.
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE contacts (id INTEGER PRIMARY KEY, name TEXT, phone TEXT)")
    conn.commit()
    conn.close()

    conn = sqlite3.connect(db_file)
    DatabaseManager._apply_migrations(conn)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(contacts)")}
    assert "whatsapp" in cols
    # Idempotent: running again is a no-op, not an error.
    DatabaseManager._apply_migrations(conn)
    conn.close()
