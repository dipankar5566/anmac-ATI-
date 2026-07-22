"""Shared export column definitions so the GUI's export dialog and every exporter format
(Excel/CSV/JSON) agree on exactly the same set of user-selectable columns.

Columns are limited to what the data model actually supports from public sources - e.g.
there's a single "best contact" (highest-ranked decision-maker found) rather than separate
guessed Sales/Procurement/Import mailbox columns, since the app never classifies an email's
department purpose without a named, self-described role behind it (see the app's public-
source-only contact policy).
"""

from __future__ import annotations

from collections.abc import Callable

from ati.core.models import Company

ColumnGetter = Callable[[Company], object]


def _contacts_summary(company: Company) -> str:
    parts = []
    for c in company.contacts:
        label = " - ".join(b for b in [c.name, c.title] if b) or (c.email or c.phone or "contact")
        detail = " ".join(
            d for d in [c.email or "", c.phone or "", f"WhatsApp {c.whatsapp}" if c.whatsapp else ""] if d
        )
        parts.append(f"{label} ({detail})" if detail else label)
    return "; ".join(parts)


def _source_urls(company: Company) -> str:
    return "; ".join(sorted({s.source_url for s in company.sources if s.source_url}))


def _best_contact_field(attr: str) -> ColumnGetter:
    def getter(company: Company):
        best = company.best_contact
        return getattr(best, attr) if best else ""

    return getter


def _ai_field(attr: str) -> ColumnGetter:
    def getter(company: Company):
        return getattr(company.ai_summary_data, attr) if company.ai_summary_data else ""

    return getter


EXPORT_COLUMNS: dict[str, tuple[str, ColumnGetter]] = {
    "name": ("Company Name", lambda c: c.name),
    "website_url": ("Website", lambda c: c.website_url or ""),
    "country": ("Country", lambda c: c.country or ""),
    "state_region": ("State/Region", lambda c: c.state_region or ""),
    "city": ("City", lambda c: c.city or ""),
    "industry_tags": ("Industry", lambda c: ", ".join(c.industry_tags)),
    "product_tags": ("Products Matched", lambda c: ", ".join(c.product_tags)),
    "lead_score": ("Lead Score", lambda c: c.lead_score),
    "status": ("Status", lambda c: c.status),
    "best_contact_name": ("Best Contact Name", _best_contact_field("name")),
    "best_contact_title": ("Best Contact Title", _best_contact_field("title")),
    "best_contact_email": ("Best Contact Email", _best_contact_field("email")),
    "best_contact_email_verified": (
        "Best Contact Email Verified",
        lambda c: c.best_contact.email_verification_status if c.best_contact else "",
    ),
    "best_contact_phone": ("Best Contact Phone", _best_contact_field("phone")),
    "best_contact_whatsapp": ("Best Contact WhatsApp", _best_contact_field("whatsapp")),
    "all_contacts": ("All Contacts", _contacts_summary),
    "business_type": ("Business Type", _ai_field("business_type")),
    "what_they_import": ("What They Import", _ai_field("what_they_import")),
    "why_buy_from_india": ("Why Buy From India", _ai_field("why_buy_from_india")),
    "risk_level": ("Risk Level", _ai_field("risk_level")),
    "opportunity_level": ("Opportunity Level", _ai_field("opportunity_level")),
    "short_summary": ("AI Summary", _ai_field("short_summary")),
    "source_urls": ("Source URLs", _source_urls),
    "notes": ("Notes", lambda c: c.notes or ""),
    "first_seen_at": ("Date Found", lambda c: c.first_seen_at),
    "last_updated_at": ("Last Updated", lambda c: c.last_updated_at),
}

DEFAULT_COLUMNS: list[str] = [
    "name", "website_url", "country", "city", "lead_score",
    "best_contact_name", "best_contact_title", "best_contact_email", "best_contact_phone",
    "best_contact_whatsapp",
    "business_type", "why_buy_from_india", "opportunity_level", "source_urls",
]
