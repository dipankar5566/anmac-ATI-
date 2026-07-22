"""Pure-asyncio search orchestrator - no Qt, no Telegram SDK - so it's unit-testable
headlessly and usable identically from both front-ends: ati.orchestration.worker wraps it
for the PySide6 GUI, and ati.telegram_bot.handlers calls it directly from the bot's own
asyncio loop. This is the one place query expansion, connector dispatch, extraction,
dedup, scoring, AI summarization, and persistence are wired together.

Extraction is AI-assisted (ati.ai.company_extractor) rather than a plain "page title =
company name" heuristic, because most general-web-search results for a product+geography
query are B2B directory/marketplace pages listing many buyer companies at once (not any
one company's own site) - treating every result as exactly one company produced garbage
names. A separate _deepen_contacts pass does one targeted follow-up search per company
that still lacks an email, looking specifically for that company's own contact/team page.

Decision-maker extraction is regex-first (cheap, English-only) with an AI fallback
(ati.ai.contact_extractor) used only when the regex pass finds no named contact on a page
- this covers non-English contact pages (e.g. German "Einkaufsleiter") without spending AI
on every page, since most English-language pages are handled by the free regex path alone.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from ati.ai.cache import AiCache
from ati.ai.client import OpenAIClient
from ati.ai.company_extractor import CompanyMention, identify_companies
from ati.ai.contact_extractor import identify_contacts
from ati.ai.decision_maker_ranker import rank_ambiguous_contacts
from ati.ai.query_expander import expand_query, local_language_for
from ati.ai.summarizer import summarize_company
from ati.config.constants import (
    CONTACT_PAGE_TERMS_BY_LANGUAGE,
    COUNTRY_TO_PHONE_REGION,
    KNOWN_DIRECTORY_DOMAINS,
    TITLE_RANK,
    WORLDWIDE_REGIONS,
)
from ati.config.settings import AppSettings
from ati.connectors.base import BudgetGuard, RateLimiter, SearchConnector
from ati.connectors.content_fetcher import ContentFetcher
from ati.connectors.google_places import GooglePlacesConnector
from ati.connectors.tavily_search import TavilySearchConnector
from ati.core.db import DatabaseManager
from ati.core.dedup import EntityResolver, canonical_domain, normalize_name
from ati.core.email_verify import EmailVerifier, MxChecker
from ati.core.extraction import (
    AddressHeuristic,
    DecisionMakerMatcher,
    EmailExtractor,
    HtmlSignalExtractor,
    PhoneExtractor,
    WhatsAppExtractor,
    role_inbox_label,
    role_inbox_priority,
)
from ati.core.models import (
    Company,
    Contact,
    ExpandedQuery,
    RawSearchResult,
    SearchQueryInput,
    SearchRecord,
    SourceRecord,
    utc_now_iso,
)
from ati.core.repository import (
    ApiUsageRepository,
    CacheRepository,
    CompanyRepository,
    ContactRepository,
    SearchRepository,
    SourceRepository,
)
from ati.core.scoring import LeadScorer, ScoringContext
from ati.orchestration.events import (
    BudgetWarning,
    ProgressEvent,
    ResultBatch,
    SearchFailed,
    SearchFinished,
    StatusMessage,
)
from ati.orchestration.hooks import (
    HOOK_POST_PERSIST,
    HOOK_POST_SCORING,
    HOOK_POST_SUMMARY,
    PipelineHooks,
)
from ati.utils.geo_data import list_country_names

logger = logging.getLogger(__name__)

# Sync callable; each front-end's own bridging code decides how to relay it onward
# (worker.py re-emits as Qt signals, telegram_bot relays as chat messages).
ProgressCallback = Callable[[ProgressEvent], Any]

# Caps how many candidate companies one search can produce even when directory pages
# expand into many mentions each - bounds both memory and the cost of the deepen-contacts
# pass, which does one extra connector call per company still missing an email.
_MAX_CANDIDATE_MULTIPLIER = 3

_DEEPEN_CONTACT_QUERY = "contact procurement manager buyer email"

# How many of a company's own pages the deepen pass will pull contact details from. Contacts
# scatter across /contact, /team, /impressum, /about - one page rarely has them all, and a
# precision-first run (few companies) has the budget headroom to read a handful each.
_MAX_DEEPEN_PAGES_PER_COMPANY = 3

# Max concurrent email verifications (each is an MX/DNS lookup on its own thread). Bounds
# how many DNS queries and thread-local DB connections are live at once while still turning
# what was a strictly serial per-contact wait into a parallel batch.
_EMAIL_VERIFY_CONCURRENCY = 8


def _phone_region_for(country: str | None) -> str | None:
    """ISO-3166 alpha-2 region hint for phonenumbers, from the search's target country, so
    locally-formatted numbers on that country's pages normalize to E.164. None if unknown."""
    if not country:
        return None
    return COUNTRY_TO_PHONE_REGION.get(country.strip().lower())


def _deepen_queries(local_language: str | None) -> list[str]:
    """Contact-page-targeted follow-up queries, in English plus the market's language when
    known. German 'Impressum'/'Kontakt' pages in particular are legally required to carry a
    named managing director + contact details, so targeting them by name pays off."""
    terms = list(CONTACT_PAGE_TERMS_BY_LANGUAGE["English"])
    if local_language and local_language in CONTACT_PAGE_TERMS_BY_LANGUAGE:
        terms = CONTACT_PAGE_TERMS_BY_LANGUAGE[local_language] + terms
    # A couple of compact queries rather than one per term - keeps connector calls bounded.
    joined = " ".join(terms[:6])
    return [f"{joined} email phone", _DEEPEN_CONTACT_QUERY]


class SearchPipeline:
    """Runs one search end-to-end and emits ProgressEvents throughout. Never raises for
    expected failure modes (missing config, network errors, budget exhaustion) - reports
    them via SearchFailed/StatusMessage instead, so a bad run can't crash the caller."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        settings: AppSettings,
        openai_api_key: str | None,
        tavily_api_key: str | None,
        google_places_api_key: str | None,
        budget_guard: BudgetGuard,
        hooks: PipelineHooks | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._openai_api_key = openai_api_key
        self._tavily_api_key = tavily_api_key
        self._google_places_api_key = google_places_api_key
        self._budget_guard = budget_guard
        self._hooks = hooks or PipelineHooks()

        self._company_repo = CompanyRepository(db)
        self._contact_repo = ContactRepository(db)
        self._source_repo = SourceRepository(db)
        self._search_repo = SearchRepository(db)
        self._usage_repo = ApiUsageRepository(db)
        self._cache_repo = CacheRepository(db)
        self._ai_cache = AiCache(db)

        self._resolver = EntityResolver(fuzzy_threshold=settings.dedup_fuzzy_threshold)
        self._scorer = LeadScorer()
        self._email_verifier = EmailVerifier(MxChecker(db))
        self._cancel_event = asyncio.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    async def estimate_cost(self, query_input: SearchQueryInput) -> dict[str, float]:
        """Rough pre-run cost estimate shown on the Search page (and Telegram /search
        conversation) before the user confirms. Deliberately conservative/approximate -
        actual spend is tracked precisely via ApiUsageRepository as the run progresses."""
        num_sub_queries = len(WORLDWIDE_REGIONS) if query_input.worldwide else 1
        capped_results = min(query_input.max_results, 50)

        # Tavily spend has three parts now: the initial expanded-query search dispatch;
        # occasional deep content fetches (Extract) for thin result pages; and the
        # deepen-contacts pass, which runs up to ~2 targeted searches for each company still
        # missing an email (assume ~60% of companies need it). ~$0.008 per credit/call.
        tavily_search_calls = num_sub_queries * 6  # ~6 expanded queries per region/search
        tavily_extract_calls = capped_results       # ~one deep fetch per result page, worst case
        tavily_deepen_calls = int(capped_results * 0.6) * 2
        tavily_cost = (tavily_search_calls + tavily_extract_calls + tavily_deepen_calls) * 0.008

        # OpenAI: 1 query expansion, one company-identification call per result page, one
        # summary per surviving company, and an occasional contact-identification fallback.
        openai_calls = 1 + capped_results + min(capped_results, 30)
        openai_cost = openai_calls * 0.0005
        return {
            "tavily_estimated_usd": round(tavily_cost, 3),
            "openai_estimated_usd": round(openai_cost, 3),
            "total_estimated_usd": round(tavily_cost + openai_cost, 3),
            "remaining_budget_today": round(self._budget_guard.remaining_today(), 3),
        }

    async def run(self, query_input: SearchQueryInput, emit: ProgressCallback) -> int:
        self._cancel_event.clear()
        search = SearchRecord(
            query_text=query_input.free_text or "",
            product=query_input.product,
            custom_product=query_input.custom_product,
            country=query_input.country,
            state_region=query_input.state_region,
            city=query_input.city,
            worldwide=query_input.worldwide,
            created_by=query_input.created_by,
        )
        search_id = self._search_repo.create(search)

        try:
            emit(StatusMessage(f"Starting search #{search_id}..."))
            openai_client = OpenAIClient(
                self._openai_api_key, self._settings.ai_model, self._budget_guard,
                self._usage_repo, search_id,
            )

            emit(StatusMessage("Expanding search intent with AI..."))
            expanded = expand_query(query_input, openai_client, self._ai_cache)
            self._search_repo.set_expanded_query(search_id, expanded)
            emit(StatusMessage(f"Expanded into {len(expanded.search_queries)} search queries"))

            connectors = self._build_connectors(search_id)
            if not any(c.is_configured() for c in connectors):
                emit(StatusMessage(
                    "No search connector is configured - add a Tavily API key in Settings.",
                    level="error",
                ))
                self._search_repo.update_status(search_id, "failed", finished_at=utc_now_iso())
                emit(SearchFailed(search_id, "No connector configured"))
                return search_id
            tavily_connector = next(
                (c for c in connectors if isinstance(c, TavilySearchConnector)), None
            )

            sub_queries = self._build_sub_queries(expanded, query_input)
            raw_results = await self._dispatch_connectors(connectors, sub_queries, query_input.max_results)
            emit(StatusMessage(f"Found {len(raw_results)} raw results, identifying companies..."))

            if self._cancel_event.is_set():
                return await self._finish(search_id, "cancelled", 0, emit)

            content_fetcher = ContentFetcher(
                self._tavily_api_key, RateLimiter(calls_per_second=2), self._budget_guard,
                self._cache_repo, self._usage_repo, search_id,
            )
            candidates = await self._extract_candidates(
                raw_results, content_fetcher, query_input, openai_client, emit
            )

            emit(StatusMessage("Deduplicating and merging companies found across sources..."))
            merged = self._resolver.resolve(candidates)

            if tavily_connector is not None and not self._cancel_event.is_set():
                await self._deepen_contacts(
                    merged, tavily_connector, content_fetcher, openai_client, query_input, emit
                )

            emit(StatusMessage(f"Scoring and summarizing {len(merged)} companies..."))
            persisted_ids = await self._score_persist_and_summarize(
                merged, search_id, query_input, expanded, openai_client, emit
            )

            return await self._finish(search_id, "completed", len(persisted_ids), emit)

        except Exception as exc:  # pragma: no cover - defensive top-level guard
            logger.exception("Search pipeline failed for search_id=%s", search_id)
            self._search_repo.update_status(search_id, "failed", finished_at=utc_now_iso())
            emit(SearchFailed(search_id, str(exc)))
            return search_id

    async def _finish(self, search_id: int, status: str, result_count: int, emit: ProgressCallback) -> int:
        self._search_repo.update_status(
            search_id, status, finished_at=utc_now_iso(), result_count=result_count
        )
        emit(SearchFinished(search_id, result_count, status))
        return search_id

    def _build_sub_queries(self, expanded: ExpandedQuery, query_input: SearchQueryInput) -> list[str]:
        if not query_input.worldwide:
            return expanded.search_queries
        # Fan a "Worldwide" search out across coarse regions instead of one unbounded query -
        # keeps the pre-run cost estimate meaningful and bounds total API calls.
        return [f"{q} {region}" for region in WORLDWIDE_REGIONS for q in expanded.search_queries]

    def _build_connectors(self, search_id: int) -> list[SearchConnector]:
        connectors: list[SearchConnector] = []
        if "tavily" in self._settings.enabled_connectors:
            connectors.append(TavilySearchConnector(
                self._tavily_api_key, RateLimiter(calls_per_second=2), self._budget_guard,
                self._cache_repo, self._usage_repo, search_id,
            ))
        if self._settings.google_places_enabled:
            connectors.append(GooglePlacesConnector(
                self._google_places_api_key, True, RateLimiter(calls_per_second=1, calls_per_day=50),
                self._budget_guard, self._usage_repo, search_id,
            ))
        return connectors

    async def _dispatch_connectors(
        self, connectors: list[SearchConnector], sub_queries: list[str], max_results: int
    ) -> list[RawSearchResult]:
        tasks = []
        per_query_limit = max(3, max_results // max(1, len(sub_queries)))
        for connector in connectors:
            if not connector.is_configured():
                continue
            for query in sub_queries:
                tasks.append(connector.search(query, max_results=per_query_limit))
        if not tasks:
            return []

        batches = await asyncio.gather(*tasks, return_exceptions=True)
        results: list[RawSearchResult] = []
        seen_urls: set[str] = set()
        for batch in batches:
            if isinstance(batch, Exception):
                logger.warning("Connector task failed: %s", batch)
                continue
            for item in batch:
                if not item.url or item.url in seen_urls:
                    continue
                seen_urls.add(item.url)
                results.append(item)
                if len(results) >= max_results:
                    return results
        return results

    async def _extract_candidates(
        self,
        raw_results: list[RawSearchResult],
        content_fetcher: ContentFetcher,
        query_input: SearchQueryInput,
        openai_client: OpenAIClient,
        emit: ProgressCallback,
    ) -> list[Company]:
        candidates: list[Company] = []
        known_countries = list_country_names()
        phone_region = _phone_region_for(query_input.country)
        candidate_cap = max(query_input.max_results * _MAX_CANDIDATE_MULTIPLIER, query_input.max_results)

        for index, result in enumerate(raw_results):
            if self._cancel_event.is_set() or len(candidates) >= candidate_cap:
                break

            text = result.raw_content or result.snippet or ""
            if len(text) < 200:
                fetched = await content_fetcher.fetch(result.url)
                if fetched:
                    text = fetched

            mentions = identify_companies(result.url, text, openai_client, self._ai_cache)
            if not mentions:
                # AI unavailable/over budget, or nothing identifiable. If this is a known
                # directory/aggregator domain, skip it outright rather than add a garbage
                # "company" named after the directory's own page title - a missing lead
                # beats a wrong one. Otherwise fall back to a plain title-based guess so
                # an individual company's own (just-AI-unreachable) page still produces
                # something.
                fallback_domain = canonical_domain(result.url)
                if fallback_domain not in KNOWN_DIRECTORY_DOMAINS:
                    fallback_name = (
                        result.title.split(" - ")[0].split(" | ")[0].strip()
                        or fallback_domain
                        or result.url
                    )
                    mentions = [CompanyMention(name=fallback_name, website_url=result.url)]

            is_sole_mention = len(mentions) == 1 and not mentions[0].from_directory_page

            for mention in mentions:
                if not mention.name:
                    continue
                candidate = self._build_company_from_mention(
                    mention, text, result, query_input, known_countries, is_sole_mention,
                )
                if is_sole_mention:
                    # Full page text is genuinely about this one company, so contact
                    # extraction (regex-first, AI fallback for non-English pages) is safe.
                    await self._populate_contacts_with_ai_fallback(
                        candidate, text, result.url, openai_client, phone_region
                    )
                candidates.append(candidate)
                if len(candidates) >= candidate_cap:
                    break

            if (index + 1) % 10 == 0:
                emit(StatusMessage(
                    f"Processed {index + 1}/{len(raw_results)} pages ({len(candidates)} companies found so far)..."
                ))

        return candidates

    def _build_company_from_mention(
        self,
        mention: CompanyMention,
        page_text: str,
        result: RawSearchResult,
        query_input: SearchQueryInput,
        known_countries: list[str],
        is_sole_mention: bool,
    ) -> Company:
        domain = (
            canonical_domain(mention.website_url) if mention.website_url
            else (canonical_domain(result.url) if is_sole_mention else None)
        )
        country = query_input.country or mention.location or None
        if not is_sole_mention and mention.location:
            # A directory lists companies from many countries, so its per-company location
            # beats the search's own country filter here. Trust it only when it names a
            # real country (not a bare city), so a foreign competitor listed on the page
            # gets its true country - and the wrong-country scoring penalty - rather than
            # being mislabeled with the target market.
            loc = mention.location.strip().lower()
            matched = next(
                (c for c in known_countries if c.lower() == loc or c.lower() in loc), None
            )
            if matched:
                country = matched
        if query_input.worldwide and not country:
            country = mention.location or AddressHeuristic.guess_country_mention(page_text, known_countries)

        company = Company(
            name=mention.name,
            normalized_name=normalize_name(mention.name),
            domain=domain,
            website_url=mention.website_url or (result.url if is_sole_mention else None),
            country=country,
            state_region=query_input.state_region if is_sole_mention else None,
            city=query_input.city if is_sole_mention else None,
            product_tags=(
                [query_input.custom_product or query_input.product]
                if (query_input.custom_product or query_input.product) else []
            ),
        )

        if is_sole_mention:
            # This page IS the company's own site (the only company found on it) - its
            # full text is genuinely about this one company. Contact extraction happens
            # in the caller (_extract_candidates), after this shell is built, via
            # _populate_contacts_with_ai_fallback.
            company.description = page_text[:400]
            company.combined_text = page_text
        else:
            # This page lists MANY companies - only the mention's own name/location is
            # trustworthy per-company here. Running email/phone extraction against the
            # whole page would misattribute other listed companies' contact details to
            # this one. _deepen_contacts looks up this company's own site separately.
            note = f"Found listed as a potential buyer/importer on {result.url}."
            company.description = note
            company.combined_text = f"{mention.name}. {note}"

        company.sources.append(SourceRecord(
            connector_name=result.connector_name, source_url=result.url,
            raw_snippet=(result.snippet or "")[:300], fetched_at=utc_now_iso(),
        ))
        return company

    @staticmethod
    def _add_role_inboxes(
        company: Company, emails: list[str], source_url: str, include_personal: bool
    ) -> None:
        """Add publishable inbox emails as usable contacts, best channel first. Role inboxes
        (export@/purchasing@/sales@/info@...) are labeled so a generic mailbox reads as an
        intentional outreach channel in the UI. When no named person was found we also keep
        a couple of personal-looking emails; alongside named people we add role inboxes only
        (a personal email with no owner named on the page would be an unattributed guess)."""
        existing = {c.email for c in company.contacts if c.email}
        role_emails = sorted(
            (e for e in emails if role_inbox_priority(e) is not None),
            key=lambda e: role_inbox_priority(e),  # type: ignore[arg-type]
        )
        chosen = list(role_emails)
        if include_personal:
            chosen += [e for e in emails if role_inbox_priority(e) is None]
        for email in chosen[:3]:
            if email in existing:
                continue
            existing.add(email)
            label = role_inbox_label(email) if role_inbox_priority(email) is not None else None
            company.contacts.append(Contact(email=email, title=label, source_url=source_url))

    @staticmethod
    def _attach_channel(company: Company, source_url: str, *, phone: str | None, whatsapp: str | None) -> None:
        """Attach a company-level phone/WhatsApp to the primary contact, or create a
        channel-only contact if there's no one to attach it to yet. Never overwrites a
        value already present."""
        if not phone and not whatsapp:
            return
        target = company.contacts[0] if company.contacts else None
        if target is None:
            company.contacts.append(Contact(phone=phone, whatsapp=whatsapp, source_url=source_url))
            return
        if phone:
            target.phone = target.phone or phone
        if whatsapp:
            target.whatsapp = target.whatsapp or whatsapp

    @staticmethod
    def _populate_contacts_from_text(
        company: Company, text: str, source_url: str, region: str | None = None
    ) -> None:
        emails = EmailExtractor.extract(text)
        phones = PhoneExtractor.extract(text, region)
        whatsapps = WhatsAppExtractor.extract(text, region)
        named_contacts = DecisionMakerMatcher.find_named_contacts(text)

        if named_contacts:
            fallback_email = emails[0] if len(emails) == 1 else None
            for person_name, raw_title in named_contacts:
                canonical, rank = DecisionMakerMatcher.match(raw_title)
                company.contacts.append(Contact(
                    name=person_name,
                    title=canonical or raw_title,
                    title_rank=rank,
                    email=fallback_email,
                    source_url=source_url,
                    is_decision_maker=rank is not None,
                ))
            # Also surface role inboxes as separate, usable contacts - they belong to no one
            # person, so this doesn't misattribute an email to a named decision-maker.
            SearchPipeline._add_role_inboxes(company, emails, source_url, include_personal=False)
        else:
            SearchPipeline._add_role_inboxes(company, emails, source_url, include_personal=True)

        SearchPipeline._attach_channel(
            company, source_url,
            phone=phones[0] if phones else None,
            whatsapp=whatsapps[0] if whatsapps else None,
        )

    async def _populate_contacts_with_ai_fallback(
        self, company: Company, text: str, source_url: str, openai_client: OpenAIClient,
        region: str | None = None,
    ) -> None:
        """Regex-first (free, English-only); only calls the AI contact extractor if regex
        found no *named* contact - an anonymous info@/sales@ mailbox alone still counts as
        "found nothing" here, since the actual goal is a named decision-maker. This keeps
        AI spend proportional to genuine language-coverage gaps rather than every page."""
        self._populate_contacts_from_text(company, text, source_url, region)
        if any(c.name for c in company.contacts):
            return

        for contact in identify_contacts(text, openai_client, self._ai_cache):
            canonical, rank = (
                DecisionMakerMatcher.match(contact.mapped_title) if contact.mapped_title else (None, None)
            )
            # If regex already found this same email anonymously (e.g. it matched the
            # email but couldn't parse an English title next to it), enrich that existing
            # contact instead of adding a second row for the same person.
            existing = next(
                (c for c in company.contacts if contact.email and c.email == contact.email), None
            )
            target = existing or Contact(source_url=source_url)
            target.name = contact.name
            target.title = canonical or contact.raw_title or contact.mapped_title
            target.title_rank = rank
            target.email = target.email or contact.email
            target.is_decision_maker = rank is not None
            if existing is None:
                company.contacts.append(target)

    async def _deepen_contacts(
        self,
        companies: list[Company],
        tavily_connector: TavilySearchConnector,
        content_fetcher: ContentFetcher,
        openai_client: OpenAIClient,
        query_input: SearchQueryInput,
        emit: ProgressCallback,
    ) -> None:
        """For companies without a contact email yet, do targeted follow-up searches for
        their own contact/team/imprint pages - in the market's own language when known
        (German 'Impressum'/'Kontakt', etc.) - and mine several of them, since contacts
        scatter across pages. Uses the same regex-first/AI-fallback path as
        _extract_candidates, so a non-English page still yields a named decision-maker.
        Best-effort: budget/rate limits already make every connector call here a graceful
        no-op once exhausted."""
        if not tavily_connector.is_configured():
            return

        needing_contact = [c for c in companies if not any(contact.email for contact in c.contacts)]
        if not needing_contact:
            return

        local_language = local_language_for(query_input)
        phone_region = _phone_region_for(query_input.country)
        deepen_queries = _deepen_queries(local_language)
        emit(StatusMessage(f"Looking up contact details for {len(needing_contact)} companies..."))

        for company in needing_contact:
            if self._cancel_event.is_set():
                break

            # Gather a few candidate pages for this company (domain-scoped if we know the
            # domain, name-scoped otherwise), de-duplicated by URL, then mine each.
            results: list[RawSearchResult] = []
            seen_urls: set[str] = set()
            for query in deepen_queries:
                if company.domain:
                    batch = await tavily_connector.search_within_domain(
                        company.domain, query, max_results=2
                    )
                elif company.name:
                    batch = await tavily_connector.search(
                        f'"{company.name}" {query}', max_results=2
                    )
                else:
                    break
                for item in batch:
                    if item.url and item.url not in seen_urls:
                        seen_urls.add(item.url)
                        results.append(item)
                if len(results) >= _MAX_DEEPEN_PAGES_PER_COMPANY:
                    break

            for result in results[:_MAX_DEEPEN_PAGES_PER_COMPANY]:
                if self._cancel_event.is_set():
                    break
                text = result.raw_content or result.snippet or ""
                if len(text) < 200:
                    fetched = await content_fetcher.fetch(result.url)
                    if fetched:
                        text = fetched
                if not text:
                    continue

                await self._populate_contacts_with_ai_fallback(
                    company, text, result.url, openai_client, phone_region
                )
                company.combined_text = f"{company.combined_text}\n{text}".strip()[:12_000]
                company.sources.append(SourceRecord(
                    connector_name=result.connector_name, source_url=result.url,
                    raw_snippet=(result.snippet or "")[:300], fetched_at=utc_now_iso(),
                ))
                if not company.domain:
                    discovered_domain = canonical_domain(result.url)
                    if discovered_domain:
                        company.domain = discovered_domain
                        company.website_url = company.website_url or result.url
                # Stop early once this company is reachable by email - the goal is met and
                # it frees budget for the companies still missing contact details.
                if any(c.email for c in company.contacts):
                    break

    async def _verify_emails(self, companies: list[Company]) -> dict[str, tuple[str, bool]]:
        """Verify every distinct email across all companies concurrently (bounded by
        _EMAIL_VERIFY_CONCURRENCY), returning {email: (status, verified)}. Each verify is a
        blocking MX/DNS lookup, so it runs in a worker thread; results are cached per-domain
        by MxChecker, so overlapping domains stay cheap."""
        emails = {c.email for company in companies for c in company.contacts if c.email}
        if not emails:
            return {}

        semaphore = asyncio.Semaphore(_EMAIL_VERIFY_CONCURRENCY)

        async def verify_one(email: str) -> tuple[str, tuple[str, bool]]:
            async with semaphore:
                return email, await asyncio.to_thread(self._email_verifier.verify, email)

        results = await asyncio.gather(*(verify_one(e) for e in emails))
        return dict(results)

    async def _score_persist_and_summarize(
        self,
        companies: list[Company],
        search_id: int,
        query_input: SearchQueryInput,
        expanded: ExpandedQuery,
        openai_client: OpenAIClient,
        emit: ProgressCallback,
    ) -> list[int]:
        product = query_input.custom_product or query_input.product or ""
        persisted_ids: list[int] = []

        # Verify every unique email once, concurrently, before the per-company loop. This
        # was previously a strictly serial DNS lookup per contact inside the loop - the
        # slowest step for a run touching many distinct domains. Deduping by email also
        # avoids re-verifying the same address that appears on more than one company.
        verification = await self._verify_emails(companies)
        verified_at = utc_now_iso()

        for rank, company in enumerate(companies, start=1):
            if self._cancel_event.is_set():
                break

            for contact in company.contacts:
                if contact.email and contact.email in verification:
                    status, verified = verification[contact.email]
                    contact.email_verification_status = status
                    contact.email_verified = verified
                    contact.email_verified_at = verified_at

            if self._settings.ai_decision_rank_enabled:
                ambiguous = [
                    (c.name, c.title) for c in company.contacts
                    if c.name and c.title and c.title_rank is None
                ]
                if ambiguous:
                    ranked_names = rank_ambiguous_contacts(ambiguous, openai_client)
                    for position, ranked_name in enumerate(ranked_names):
                        for contact in company.contacts:
                            if contact.name == ranked_name and contact.title_rank is None:
                                contact.title_rank = len(TITLE_RANK) + position
                                contact.is_decision_maker = True

            lowered_text = company.combined_text.lower()
            signals = HtmlSignalExtractor.extract(company.website_url or "", lowered_text)
            ctx = ScoringContext(
                combined_text=lowered_text,
                https=signals.https,
                pages_crawled=max(1, len(company.sources)),
                fetch_failures=0,
                copyright_year=signals.copyright_year,
                employee_count_hint=signals.employee_count_hint,
                target_country=None if query_input.worldwide else query_input.country,
                worldwide_search=query_input.worldwide,
                target_company_types=expanded.target_company_types,
                target_product_keywords=expanded.industry_filters + ([product] if product else []),
                exact_product_match=bool(product) and product.lower() in lowered_text,
                synonym_product_match=any(kw.lower() in lowered_text for kw in expanded.industry_filters),
            )
            company.score_breakdown = self._scorer.score(company, ctx)
            company.lead_score = company.score_breakdown.total
            self._hooks.run(HOOK_POST_SCORING, company)

            summary = summarize_company(
                company.name, company.country, product, company.combined_text,
                openai_client, self._ai_cache, domain=company.domain,
            )
            # Second-pass validation piggybacked on this same call (see AiSummary): drops
            # individual people / unrelated businesses / competing Indian exporters that
            # upstream company-identification sometimes mistakenly includes. Fails open -
            # if the AI is unavailable (summary is None), nothing gets excluded here.
            if summary is not None and not summary.is_plausible_buyer:
                logger.info(
                    "Excluding %r from results: AI validation flagged it as not a plausible buyer",
                    company.name,
                )
                continue
            if summary:
                company.ai_summary_data = summary
            self._hooks.run(HOOK_POST_SUMMARY, company)

            company_id = self._company_repo.upsert(company)
            self._contact_repo.replace_all_for_company(company_id, company.contacts)
            for source in company.sources:
                self._source_repo.add_source(company_id, source)
            self._search_repo.add_result(
                search_id, company_id, company.lead_score, rank,
                company.sources[0].connector_name if company.sources else "",
            )
            persisted_ids.append(company_id)
            self._hooks.run(HOOK_POST_PERSIST, company)

            if rank % 5 == 0:
                emit(ResultBatch(company_ids=persisted_ids[-5:]))
                spent = self._budget_guard.spent_today()
                if spent >= self._budget_guard.daily_budget_usd * 0.9:
                    emit(BudgetWarning(spent_today=spent, daily_budget=self._budget_guard.daily_budget_usd))

        remainder = len(persisted_ids) % 5
        if remainder:
            emit(ResultBatch(company_ids=persisted_ids[-remainder:]))

        return persisted_ids
