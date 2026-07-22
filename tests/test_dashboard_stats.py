"""CompanyRepository.stats_by_country() - per-country aggregates (lead count, average lead
score, verified-contact %) for the Dashboard world map, plus the unmapped-lead count for
country strings that don't resolve to a centroid (ati.utils.geo_data.resolve_country_centroid)."""

from __future__ import annotations

from ati.core.db import DatabaseManager
from ati.core.models import Company, Contact
from ati.core.repository import CompanyRepository, ContactRepository


def _add_company(db: DatabaseManager, *, name: str, country: str, score: float) -> Company:
    repo = CompanyRepository(db)
    company = Company(name=name, normalized_name=name.lower(), country=country, lead_score=score)
    company.id = repo.upsert(company)
    return company


def test_stats_by_country_aggregates_count_and_avg_score(db: DatabaseManager):
    _add_company(db, name="A", country="United States", score=80)
    _add_company(db, name="B", country="United States", score=60)
    _add_company(db, name="C", country="India", score=50)

    result = CompanyRepository(db).stats_by_country()
    rows = {r["country"]: r for r in result["rows"]}

    assert rows["United States"]["count"] == 2
    assert rows["United States"]["avg_score"] == 70.0
    assert rows["India"]["count"] == 1
    assert rows["India"]["avg_score"] == 50.0
    assert result["unmapped_count"] == 0


def test_stats_by_country_computes_verified_contact_percentage(db: DatabaseManager):
    contact_repo = ContactRepository(db)
    verified = _add_company(db, name="Verified Co", country="Germany", score=70)
    contact_repo.add_contact(
        verified.id, Contact(company_id=verified.id, email="a@example.com", email_verification_status="valid")
    )
    unverified = _add_company(db, name="Unverified Co", country="Germany", score=70)
    contact_repo.add_contact(
        unverified.id,
        Contact(company_id=unverified.id, email="b@example.com", email_verification_status="unknown"),
    )

    result = CompanyRepository(db).stats_by_country()
    row = next(r for r in result["rows"] if r["country"] == "Germany")
    assert row["count"] == 2
    assert row["verified_pct"] == 50.0


def test_stats_by_country_counts_unmapped_countries_without_dropping_the_lead(db: DatabaseManager):
    _add_company(db, name="A", country="United States", score=80)
    _add_company(db, name="B", country="Narnia", score=40)  # doesn't resolve to a centroid

    result = CompanyRepository(db).stats_by_country()
    countries = {r["country"] for r in result["rows"]}

    assert "United States" in countries
    assert "Narnia" not in countries
    assert result["unmapped_count"] == 1


def test_stats_by_country_with_no_companies(db: DatabaseManager):
    result = CompanyRepository(db).stats_by_country()
    assert result == {"rows": [], "unmapped_count": 0}


def test_stats_by_country_includes_lat_lon_for_mapped_rows(db: DatabaseManager):
    _add_company(db, name="A", country="United States", score=80)
    result = CompanyRepository(db).stats_by_country()
    row = result["rows"][0]
    assert row["lat"] == 39.8
    assert row["lon"] == -98.6
