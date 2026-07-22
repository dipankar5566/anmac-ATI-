"""Repository layer: all SQL lives here so the rest of the app works with plain dataclasses
(ati.core.models) instead of sqlite3.Row objects or raw SQL. Every repository takes a
DatabaseManager and is safe to use from any thread (each thread gets its own connection -
see ati.core.db).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from ati.core.db import DatabaseManager
from ati.core.models import (
    AiSummary,
    Company,
    Contact,
    ExpandedQuery,
    ScoreBreakdown,
    SearchRecord,
    SourceRecord,
    utc_now_iso,
)
from ati.utils.geo_data import resolve_country_centroid


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    return json.loads(value)


# --------------------------------------------------------------------------------------
# Companies
# --------------------------------------------------------------------------------------


class CompanyRepository:
    """CRUD + filtered listing for de-duplicated leads."""

    _ORDER_WHITELIST = {"lead_score DESC", "lead_score ASC", "last_updated_at DESC", "name ASC"}

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_company(row) -> Company:
        return Company(
            id=row["id"],
            name=row["name"],
            normalized_name=row["normalized_name"],
            domain=row["domain"],
            website_url=row["website_url"],
            country=row["country"],
            state_region=row["state_region"],
            city=row["city"],
            industry_tags=_loads(row["industry_tags"], []),
            product_tags=_loads(row["product_tags"], []),
            company_size_signal=row["company_size_signal"],
            description=row["description"],
            ai_summary_data=(
                AiSummary.from_json_dict(_loads(row["ai_summary_json"], {}))
                if row["ai_summary_json"]
                else None
            ),
            lead_score=row["lead_score"],
            score_breakdown=(
                ScoreBreakdown.from_json_dict(_loads(row["score_breakdown_json"], {}))
                if row["score_breakdown_json"]
                else None
            ),
            status=row["status"],
            notes=row["notes"],
            first_seen_at=row["first_seen_at"],
            last_updated_at=row["last_updated_at"],
            last_scraped_at=row["last_scraped_at"],
        )

    def get_by_id(self, company_id: int, *, with_related: bool = True) -> Company | None:
        row = self._db.query_one("SELECT * FROM companies WHERE id = ?", (company_id,))
        if row is None:
            return None
        company = self._row_to_company(row)
        if with_related:
            self._attach_related([company])
        return company

    def get_by_domain(self, domain: str) -> Company | None:
        row = self._db.query_one("SELECT * FROM companies WHERE domain = ?", (domain,))
        return self._row_to_company(row) if row else None

    def get_by_normalized_name(self, normalized_name: str, country: str | None = None) -> Company | None:
        if country:
            row = self._db.query_one(
                "SELECT * FROM companies WHERE normalized_name = ? AND country = ? LIMIT 1",
                (normalized_name, country),
            )
        else:
            row = self._db.query_one(
                "SELECT * FROM companies WHERE normalized_name = ? LIMIT 1", (normalized_name,)
            )
        return self._row_to_company(row) if row else None

    def upsert(self, company: Company) -> int:
        """Insert or update a company, matching by id, then domain, then normalized_name+country.
        Returns the persisted row id (also set on company.id)."""
        now = utc_now_iso()
        existing_id = company.id
        if existing_id is None and company.domain:
            existing = self.get_by_domain(company.domain)
            existing_id = existing.id if existing else None
        if existing_id is None and not company.domain:
            existing = self.get_by_normalized_name(company.normalized_name, company.country)
            existing_id = existing.id if existing else None

        params = (
            company.name,
            company.normalized_name,
            company.domain,
            company.website_url,
            company.country,
            company.state_region,
            company.city,
            _dumps(company.industry_tags),
            _dumps(company.product_tags),
            company.company_size_signal,
            company.description,
            _dumps(company.ai_summary_data.to_json_dict()) if company.ai_summary_data else None,
            company.lead_score,
            _dumps(company.score_breakdown.to_json_dict()) if company.score_breakdown else None,
            company.status,
            company.notes,
        )

        if existing_id is not None:
            self._db.execute(
                """UPDATE companies SET
                     name = ?, normalized_name = ?, domain = ?, website_url = ?, country = ?,
                     state_region = ?, city = ?, industry_tags = ?, product_tags = ?,
                     company_size_signal = ?, description = ?, ai_summary_json = ?, lead_score = ?,
                     score_breakdown_json = ?, status = ?, notes = ?,
                     last_updated_at = ?, last_scraped_at = ?
                   WHERE id = ?""",
                params + (now, company.last_scraped_at or now, existing_id),
            )
            company.id = existing_id
            return existing_id

        cur = self._db.execute(
            """INSERT INTO companies (
                 name, normalized_name, domain, website_url, country, state_region, city,
                 industry_tags, product_tags, company_size_signal, description, ai_summary_json,
                 lead_score, score_breakdown_json, status, notes,
                 first_seen_at, last_updated_at, last_scraped_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            params + (company.first_seen_at or now, now, company.last_scraped_at or now),
        )
        company.id = cur.lastrowid
        return company.id

    def delete(self, company_id: int) -> None:
        """Delete a company and (via ON DELETE CASCADE) its contacts and sources."""
        self._db.execute("DELETE FROM companies WHERE id = ?", (company_id,))

    def _attach_related(self, companies: list[Company]) -> None:
        if not companies:
            return
        ids = [c.id for c in companies if c.id is not None]
        if not ids:
            return
        by_id = {c.id: c for c in companies}
        placeholders = ",".join("?" for _ in ids)

        for row in self._db.query(
            f"SELECT * FROM contacts WHERE company_id IN ({placeholders}) "
            f"ORDER BY title_rank IS NULL, title_rank ASC",
            tuple(ids),
        ):
            by_id[row["company_id"]].contacts.append(ContactRepository._row_to_contact(row))

        for row in self._db.query(
            f"SELECT * FROM sources WHERE company_id IN ({placeholders}) ORDER BY fetched_at DESC",
            tuple(ids),
        ):
            by_id[row["company_id"]].sources.append(SourceRepository._row_to_source(row))

    def list_leads(
        self,
        *,
        text: str | None = None,
        min_score: float | None = None,
        max_score: float | None = None,
        country: str | None = None,
        verified_only: bool = False,
        status: str | None = None,
        limit: int = 1000,
        order_by: str = "lead_score DESC",
        with_related: bool = True,
    ) -> list[Company]:
        if order_by not in self._ORDER_WHITELIST:
            order_by = "lead_score DESC"

        clauses: list[str] = []
        params: list[Any] = []

        if text:
            clauses.append("(name LIKE ? OR description LIKE ?)")
            like = f"%{text}%"
            params.extend([like, like])
        if min_score is not None:
            clauses.append("lead_score >= ?")
            params.append(min_score)
        if max_score is not None:
            clauses.append("lead_score <= ?")
            params.append(max_score)
        if country:
            clauses.append("country = ?")
            params.append(country)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if verified_only:
            clauses.append(
                "id IN (SELECT company_id FROM contacts WHERE email_verification_status = 'valid')"
            )

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM companies {where} ORDER BY {order_by} LIMIT ?"
        params.append(limit)

        companies = [self._row_to_company(row) for row in self._db.query(sql, tuple(params))]
        if with_related:
            self._attach_related(companies)
        return companies

    def top_leads(self, limit: int = 10, min_score: float = 0.0) -> list[Company]:
        return self.list_leads(min_score=min_score, limit=limit, order_by="lead_score DESC")

    def stats(self) -> dict[str, Any]:
        """Aggregate numbers for the dashboard cards + charts."""
        total = self._db.query_one("SELECT COUNT(*) AS n FROM companies")["n"]
        avg_score_row = self._db.query_one("SELECT AVG(lead_score) AS avg FROM companies")
        avg_score = avg_score_row["avg"] or 0.0
        top_countries = self._db.query(
            "SELECT country, COUNT(*) AS n FROM companies WHERE country IS NOT NULL "
            "GROUP BY country ORDER BY n DESC LIMIT 10"
        )
        score_buckets = self._db.query(
            """SELECT CAST(lead_score / 10 AS INTEGER) * 10 AS bucket, COUNT(*) AS n
               FROM companies GROUP BY bucket ORDER BY bucket"""
        )
        return {
            "total_companies": total,
            "avg_score": round(avg_score, 1),
            "top_countries": [(r["country"], r["n"]) for r in top_countries],
            "score_distribution": [(r["bucket"], r["n"]) for r in score_buckets],
        }

    def stats_by_country(self) -> dict[str, Any]:
        """Per-country aggregates for the Dashboard world map
        (ati.gui.widgets.world_map_chart.WorldMapChart): lead count, average lead score, and
        verified-contact % per country, plus how many leads didn't resolve to a map
        position (an unrecognized/free-text country string - see
        ati.utils.geo_data.resolve_country_centroid) so that gap is visible rather than
        silently dropped."""
        rows = self._db.query(
            """SELECT
                 country,
                 COUNT(*) AS n,
                 AVG(lead_score) AS avg_score,
                 SUM(CASE WHEN id IN
                       (SELECT company_id FROM contacts WHERE email_verification_status = 'valid')
                     THEN 1 ELSE 0 END) AS verified_n
               FROM companies
               WHERE country IS NOT NULL
               GROUP BY country"""
        )
        mapped: list[dict[str, Any]] = []
        unmapped_count = 0
        for row in rows:
            centroid = resolve_country_centroid(row["country"])
            if centroid is None:
                unmapped_count += row["n"]
                continue
            lat, lon = centroid
            mapped.append({
                "country": row["country"],
                "count": row["n"],
                "avg_score": round(row["avg_score"] or 0.0, 1),
                "verified_pct": round(100.0 * (row["verified_n"] or 0) / row["n"], 1),
                "lat": lat,
                "lon": lon,
            })
        return {"rows": mapped, "unmapped_count": unmapped_count}


# --------------------------------------------------------------------------------------
# Contacts
# --------------------------------------------------------------------------------------


class ContactRepository:
    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_contact(row) -> Contact:
        return Contact(
            id=row["id"],
            company_id=row["company_id"],
            name=row["name"],
            title=row["title"],
            title_rank=row["title_rank"],
            email=row["email"],
            email_verified=bool(row["email_verified"]),
            email_verification_status=row["email_verification_status"],
            email_verified_at=row["email_verified_at"],
            phone=row["phone"],
            whatsapp=row["whatsapp"] if "whatsapp" in row.keys() else None,
            source_url=row["source_url"],
            is_decision_maker=bool(row["is_decision_maker"]),
            created_at=row["created_at"],
        )

    def add_contact(self, company_id: int, contact: Contact) -> int:
        cur = self._db.execute(
            """INSERT INTO contacts (
                 company_id, name, title, title_rank, email, email_verified,
                 email_verification_status, email_verified_at, phone, whatsapp, source_url,
                 is_decision_maker, created_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                company_id,
                contact.name,
                contact.title,
                contact.title_rank,
                contact.email,
                int(contact.email_verified),
                contact.email_verification_status,
                contact.email_verified_at,
                contact.phone,
                contact.whatsapp,
                contact.source_url,
                int(contact.is_decision_maker),
                contact.created_at,
            ),
        )
        contact.id = cur.lastrowid
        contact.company_id = company_id
        return contact.id

    def replace_all_for_company(self, company_id: int, contacts: list[Contact]) -> None:
        """Used by dedup/merge: replace a company's contact list with the deduplicated set."""
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM contacts WHERE company_id = ?", (company_id,))
            for contact in contacts:
                conn.execute(
                    """INSERT INTO contacts (
                         company_id, name, title, title_rank, email, email_verified,
                         email_verification_status, email_verified_at, phone, whatsapp,
                         source_url, is_decision_maker, created_at
                       ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        company_id,
                        contact.name,
                        contact.title,
                        contact.title_rank,
                        contact.email,
                        int(contact.email_verified),
                        contact.email_verification_status,
                        contact.email_verified_at,
                        contact.phone,
                        contact.whatsapp,
                        contact.source_url,
                        int(contact.is_decision_maker),
                        contact.created_at,
                    ),
                )

    def list_for_company(self, company_id: int) -> list[Contact]:
        rows = self._db.query(
            "SELECT * FROM contacts WHERE company_id = ? ORDER BY title_rank IS NULL, title_rank ASC",
            (company_id,),
        )
        return [self._row_to_contact(r) for r in rows]

    def update_verification(
        self, contact_id: int, status: str, verified: bool, verified_at: str | None = None
    ) -> None:
        self._db.execute(
            "UPDATE contacts SET email_verification_status = ?, email_verified = ?, "
            "email_verified_at = ? WHERE id = ?",
            (status, int(verified), verified_at or utc_now_iso(), contact_id),
        )


# --------------------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------------------


class SourceRepository:
    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_source(row) -> SourceRecord:
        return SourceRecord(
            id=row["id"],
            company_id=row["company_id"],
            connector_name=row["connector_name"],
            source_url=row["source_url"],
            raw_snippet=row["raw_snippet"],
            fetched_at=row["fetched_at"],
            http_status=row["http_status"],
            content_hash=row["content_hash"],
        )

    def add_source(self, company_id: int, source: SourceRecord) -> int:
        cur = self._db.execute(
            """INSERT INTO sources (
                 company_id, connector_name, source_url, raw_snippet, fetched_at,
                 http_status, content_hash
               ) VALUES (?,?,?,?,?,?,?)""",
            (
                company_id,
                source.connector_name,
                source.source_url,
                source.raw_snippet,
                source.fetched_at,
                source.http_status,
                source.content_hash,
            ),
        )
        source.id = cur.lastrowid
        source.company_id = company_id
        return source.id

    def list_for_company(self, company_id: int) -> list[SourceRecord]:
        rows = self._db.query(
            "SELECT * FROM sources WHERE company_id = ? ORDER BY fetched_at DESC", (company_id,)
        )
        return [self._row_to_source(r) for r in rows]


# --------------------------------------------------------------------------------------
# Searches
# --------------------------------------------------------------------------------------


class SearchRepository:
    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_search(row) -> SearchRecord:
        expanded_raw = _loads(row["expanded_query_json"], None)
        expanded = ExpandedQuery(**expanded_raw) if expanded_raw else None
        return SearchRecord(
            id=row["id"],
            query_text=row["query_text"],
            product=row["product"],
            custom_product=row["custom_product"],
            country=row["country"],
            state_region=row["state_region"],
            city=row["city"],
            worldwide=bool(row["worldwide"]),
            expanded_query=expanded,
            connectors_used=_loads(row["connectors_used"], []),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            result_count=row["result_count"],
            status=row["status"],
            notes=row["notes"],
            created_by=row["created_by"],
        )

    def create(self, search: SearchRecord) -> int:
        cur = self._db.execute(
            """INSERT INTO searches (
                 query_text, product, custom_product, country, state_region, city, worldwide,
                 expanded_query_json, connectors_used, started_at, finished_at, result_count,
                 status, notes, created_by
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                search.query_text,
                search.product,
                search.custom_product,
                search.country,
                search.state_region,
                search.city,
                int(search.worldwide),
                _dumps(search.expanded_query.__dict__) if search.expanded_query else None,
                _dumps(search.connectors_used),
                search.started_at,
                search.finished_at,
                search.result_count,
                search.status,
                search.notes,
                search.created_by,
            ),
        )
        search.id = cur.lastrowid
        return search.id

    def update_status(
        self, search_id: int, status: str, finished_at: str | None = None, result_count: int | None = None
    ) -> None:
        sets = ["status = ?"]
        params: list[Any] = [status]
        if finished_at is not None:
            sets.append("finished_at = ?")
            params.append(finished_at)
        if result_count is not None:
            sets.append("result_count = ?")
            params.append(result_count)
        params.append(search_id)
        self._db.execute(f"UPDATE searches SET {', '.join(sets)} WHERE id = ?", tuple(params))

    def set_expanded_query(self, search_id: int, expanded: ExpandedQuery) -> None:
        self._db.execute(
            "UPDATE searches SET expanded_query_json = ? WHERE id = ?",
            (_dumps(expanded.__dict__), search_id),
        )

    def update_notes(self, search_id: int, notes: str) -> None:
        self._db.execute("UPDATE searches SET notes = ? WHERE id = ?", (notes, search_id))

    def add_result(
        self,
        search_id: int,
        company_id: int,
        score_at_search: float,
        rank_in_results: int,
        matched_via_connector: str,
    ) -> None:
        self._db.execute(
            """INSERT INTO search_results (search_id, company_id, score_at_search, rank_in_results, matched_via_connector)
               VALUES (?,?,?,?,?)
               ON CONFLICT(search_id, company_id) DO UPDATE SET
                 score_at_search = excluded.score_at_search,
                 rank_in_results = excluded.rank_in_results,
                 matched_via_connector = excluded.matched_via_connector""",
            (search_id, company_id, score_at_search, rank_in_results, matched_via_connector),
        )

    def get(self, search_id: int) -> SearchRecord | None:
        row = self._db.query_one("SELECT * FROM searches WHERE id = ?", (search_id,))
        return self._row_to_search(row) if row else None

    def list_recent(self, limit: int = 50) -> list[SearchRecord]:
        rows = self._db.query("SELECT * FROM searches ORDER BY started_at DESC LIMIT ?", (limit,))
        return [self._row_to_search(r) for r in rows]

    def list_result_companies(self, search_id: int, company_repo: CompanyRepository) -> list[Company]:
        rows = self._db.query(
            """SELECT c.* FROM companies c
               JOIN search_results sr ON sr.company_id = c.id
               WHERE sr.search_id = ?
               ORDER BY sr.rank_in_results ASC""",
            (search_id,),
        )
        companies = [company_repo._row_to_company(r) for r in rows]
        company_repo._attach_related(companies)
        return companies

    def delete(self, search_id: int) -> None:
        """Deletes the search record only; the companies it found are untouched."""
        self._db.execute("DELETE FROM searches WHERE id = ?", (search_id,))


# --------------------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------------------


class SettingsRepository:
    """Generic JSON-per-key store backing ati.config.settings.AppSettings."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def get(self, key: str, default: Any = None) -> Any:
        row = self._db.query_one("SELECT value FROM settings WHERE key = ?", (key,))
        if row is None:
            return default
        return json.loads(row["value"])

    def set(self, key: str, value: Any) -> None:
        self._db.execute(
            """INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at""",
            (key, _dumps(value), utc_now_iso()),
        )

    def get_all(self) -> dict[str, Any]:
        rows = self._db.query("SELECT key, value FROM settings")
        return {r["key"]: json.loads(r["value"]) for r in rows}


# --------------------------------------------------------------------------------------
# API usage / budget tracking
# --------------------------------------------------------------------------------------


class ApiUsageRepository:
    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def log(
        self,
        provider: str,
        operation: str,
        *,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_estimate: float = 0.0,
        success: bool = True,
        error_message: str | None = None,
        search_id: int | None = None,
    ) -> None:
        self._db.execute(
            """INSERT INTO api_usage_log (
                 timestamp, provider, operation, tokens_in, tokens_out, cost_estimate,
                 success, error_message, search_id
               ) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                utc_now_iso(),
                provider,
                operation,
                tokens_in,
                tokens_out,
                cost_estimate,
                int(success),
                error_message,
                search_id,
            ),
        )

    def spend_since(self, since_iso: str, provider: str | None = None) -> float:
        if provider:
            row = self._db.query_one(
                "SELECT COALESCE(SUM(cost_estimate), 0) AS total FROM api_usage_log "
                "WHERE timestamp >= ? AND provider = ?",
                (since_iso, provider),
            )
        else:
            row = self._db.query_one(
                "SELECT COALESCE(SUM(cost_estimate), 0) AS total FROM api_usage_log WHERE timestamp >= ?",
                (since_iso,),
            )
        return float(row["total"])

    def spend_today(self, provider: str | None = None) -> float:
        start_of_day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        return self.spend_since(start_of_day.isoformat(), provider)


# --------------------------------------------------------------------------------------
# Generic search-result cache (connectors)
# --------------------------------------------------------------------------------------


class CacheRepository:
    """TTL cache for connector search responses, keyed by a caller-supplied hash."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def get(self, cache_key: str) -> Any | None:
        row = self._db.query_one(
            "SELECT response_json, expires_at FROM search_cache WHERE cache_key = ?", (cache_key,)
        )
        if row is None or row["expires_at"] < utc_now_iso():
            return None
        return json.loads(row["response_json"])

    def set(self, cache_key: str, connector_name: str, response: Any, ttl_days: int) -> None:
        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(days=ttl_days)).isoformat()
        self._db.execute(
            """INSERT INTO search_cache (cache_key, connector_name, response_json, created_at, expires_at)
               VALUES (?,?,?,?,?)
               ON CONFLICT(cache_key) DO UPDATE SET
                 response_json = excluded.response_json,
                 created_at = excluded.created_at,
                 expires_at = excluded.expires_at""",
            (cache_key, connector_name, _dumps(response), now.isoformat(), expires_at),
        )
