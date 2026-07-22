"""Plain dataclasses shared across the whole pipeline: connectors -> extraction -> scoring
-> AI -> persistence -> GUI/Telegram. Keeping these dependency-free (no Qt, no DB, no SDKs)
is what lets ati.orchestration.search_pipeline stay unit-testable and front-end-agnostic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now_iso() -> str:
    """ISO-8601 UTC timestamp used consistently for every *_at field in the app."""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Contact:
    """A named or general contact found for a company, with decision-maker ranking
    and email verification state attached."""

    id: int | None = None
    company_id: int | None = None
    name: str | None = None
    title: str | None = None
    title_rank: int | None = None  # index into config.constants.TITLE_RANK; lower = more senior
    email: str | None = None
    email_verified: bool = False
    email_verification_status: str = "unknown"  # valid / invalid / unknown / mx_fail
    email_verified_at: str | None = None
    phone: str | None = None
    whatsapp: str | None = None  # E.164 number a company published as a WhatsApp contact
    source_url: str | None = None
    is_decision_maker: bool = False
    created_at: str = field(default_factory=utc_now_iso)


@dataclass
class SourceRecord:
    """Provenance for a piece of company/contact data - which connector, which URL, when.
    Retained even after merges so any collected personal data can be traced to its public origin."""

    id: int | None = None
    company_id: int | None = None
    connector_name: str = ""
    source_url: str = ""
    raw_snippet: str | None = None
    fetched_at: str = field(default_factory=utc_now_iso)
    http_status: int | None = None
    content_hash: str | None = None


@dataclass
class ScoreFactor:
    raw: float          # 0.0-1.0 raw signal strength
    weight: float        # points this factor is worth out of 100
    contribution: float  # raw * weight, i.e. points actually earned


@dataclass
class ScoreBreakdown:
    """Explainable lead score: total plus a per-factor contribution table for the GUI detail panel."""

    total: float
    factors: dict[str, ScoreFactor] = field(default_factory=dict)

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "factors": {
                name: {"raw": f.raw, "weight": f.weight, "contribution": f.contribution}
                for name, f in self.factors.items()
            },
        }

    @classmethod
    def from_json_dict(cls, data: dict[str, Any]) -> "ScoreBreakdown":
        factors = {
            name: ScoreFactor(raw=v["raw"], weight=v["weight"], contribution=v["contribution"])
            for name, v in data.get("factors", {}).items()
        }
        return cls(total=data.get("total", 0.0), factors=factors)


@dataclass
class AiSummary:
    """Structured output of ai.summarizer.summarize_company(). is_plausible_buyer is a
    second-pass validation piggybacked onto this same call (not a separate API call) that
    catches individual people / unrelated businesses / competing Indian exporters that
    upstream company-identification sometimes mistakenly includes - defaults True so a
    missing field (or AI being unavailable, where summarize_company returns None entirely)
    never silently drops a lead."""

    short_summary: str = ""
    business_type: str = ""
    what_they_import: str = ""
    why_buy_from_india: str = ""
    risk_level: str = "unknown"        # low / medium / high / unknown
    opportunity_level: str = "unknown"  # low / medium / high / unknown
    is_plausible_buyer: bool = True

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "short_summary": self.short_summary,
            "business_type": self.business_type,
            "what_they_import": self.what_they_import,
            "why_buy_from_india": self.why_buy_from_india,
            "risk_level": self.risk_level,
            "opportunity_level": self.opportunity_level,
            "is_plausible_buyer": self.is_plausible_buyer,
        }

    @classmethod
    def from_json_dict(cls, data: dict[str, Any]) -> "AiSummary":
        return cls(
            short_summary=data.get("short_summary", ""),
            business_type=data.get("business_type", ""),
            what_they_import=data.get("what_they_import", ""),
            why_buy_from_india=data.get("why_buy_from_india", ""),
            risk_level=data.get("risk_level", "unknown"),
            opportunity_level=data.get("opportunity_level", "unknown"),
            is_plausible_buyer=data.get("is_plausible_buyer", True),
        )


@dataclass
class Company:
    """A de-duplicated lead. contacts/sources are populated when loaded via CompanyRepository
    with related rows; they are empty on a freshly-extracted, not-yet-persisted candidate."""

    id: int | None = None
    name: str = ""
    normalized_name: str = ""
    domain: str | None = None
    website_url: str | None = None
    country: str | None = None
    state_region: str | None = None
    city: str | None = None
    industry_tags: list[str] = field(default_factory=list)
    product_tags: list[str] = field(default_factory=list)
    company_size_signal: float | None = None
    description: str | None = None
    ai_summary_data: AiSummary | None = None
    lead_score: float = 0.0
    score_breakdown: ScoreBreakdown | None = None
    status: str = "new"  # new / reviewed / contacted / archived
    notes: str | None = None
    first_seen_at: str = field(default_factory=utc_now_iso)
    last_updated_at: str = field(default_factory=utc_now_iso)
    last_scraped_at: str | None = None
    contacts: list[Contact] = field(default_factory=list)
    sources: list[SourceRecord] = field(default_factory=list)

    # Transient, pipeline-run-only field: the (capped) concatenation of scraped text this
    # candidate was built/merged from. Used as scoring.ScoringContext input and as the AI
    # summarizer's page_text - never persisted to the database (see repository.py, which
    # only reads/writes the columns above).
    combined_text: str = field(default="", repr=False)

    @property
    def ai_summary_text(self) -> str:
        return self.ai_summary_data.short_summary if self.ai_summary_data else ""

    @property
    def best_contact(self) -> Contact | None:
        """The most senior decision-maker contact, if any (lowest title_rank wins)."""
        ranked = [c for c in self.contacts if c.title_rank is not None]
        if not ranked:
            return None
        return min(ranked, key=lambda c: c.title_rank)  # type: ignore[arg-type,return-value]

    @property
    def is_reachable(self) -> bool:
        """True if there's any way to actually contact this lead - an email, a phone
        number, or a WhatsApp number. A lead with none of these is effectively dead weight
        for outreach, so this feeds both scoring and the UI's reachability indicator."""
        return any(c.email or c.phone or c.whatsapp for c in self.contacts)


@dataclass
class RawSearchResult:
    """One hit from a connector, before extraction/scoring."""

    title: str
    url: str
    snippet: str = ""
    connector_name: str = ""
    raw_content: str | None = None  # full page text, if the connector already fetched it


@dataclass
class ExpandedQuery:
    """Output of ai.query_expander.expand_query(): the AI's interpretation of search intent."""

    original_input: str
    search_queries: list[str] = field(default_factory=list)
    target_company_types: list[str] = field(default_factory=list)
    industry_filters: list[str] = field(default_factory=list)


@dataclass
class SearchQueryInput:
    """The raw user request, before AI expansion. Shared shape for both the GUI Search page
    and the Telegram /search conversation."""

    product: str | None = None
    custom_product: str | None = None
    country: str | None = None
    state_region: str | None = None
    city: str | None = None
    worldwide: bool = False
    free_text: str = ""
    max_results: int = 50
    created_by: str = "gui"  # 'gui' or 'telegram'


@dataclass
class SearchRecord:
    """Persisted record of a search run, whatever front-end triggered it."""

    id: int | None = None
    query_text: str = ""
    product: str | None = None
    custom_product: str | None = None
    country: str | None = None
    state_region: str | None = None
    city: str | None = None
    worldwide: bool = False
    expanded_query: ExpandedQuery | None = None
    connectors_used: list[str] = field(default_factory=list)
    started_at: str = field(default_factory=utc_now_iso)
    finished_at: str | None = None
    result_count: int = 0
    status: str = "running"  # running / completed / failed / cancelled
    notes: str | None = None
    created_by: str = "gui"
