"""Prompt templates for the app's OpenAI call sites. Centralized here so wording changes
never require touching the calling code in query_expander/summarizer/decision_maker_ranker/
company_extractor.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ati.core.models import AiSummary

QUERY_EXPANSION_SYSTEM = (
    "You are a B2B export lead-generation research assistant for an Indian food export "
    "company. Given a product and a target geography, expand the search intent into a "
    "focused list of web search queries and the types of companies most likely to buy "
    "this product (importers, distributors, retailers, and other channel types relevant "
    "to the specific product). Respond only with the requested JSON object, no prose."
)


def build_query_expansion_prompt(
    product: str,
    country: str | None,
    state_region: str | None,
    city: str | None,
    worldwide: bool,
    free_text: str,
    local_language: str | None = None,
) -> str:
    geo = "Worldwide" if worldwide else ", ".join(p for p in [city, state_region, country] if p)
    language_instruction = ""
    if local_language:
        # Local-language queries surface buyers (and their contact pages) that English-only
        # queries miss in a non-English market - a big recall win when going deep in one country.
        language_instruction = (
            f"  IMPORTANT: the target market's main business language is {local_language}. "
            f"Make roughly half of the search_queries in {local_language} (using the local "
            f"words for importer/distributor/wholesaler and the product) and the rest in "
            f"English, so both local-language and English company pages are found.\n"
        )
    return (
        f"Product: {product}\n"
        f"Target geography: {geo or 'Not specified'}\n"
        f"Additional context from the user: {free_text or 'None'}\n\n"
        "Return a JSON object with these keys:\n"
        '  "search_queries": 4 to 8 specific web search query strings likely to surface real '
        "companies that might buy this product (vary the phrasing and channel type, and "
        "include the geography in each query),\n"
        + language_instruction +
        '  "target_company_types": 4 to 10 short company/channel type labels (e.g. "organic '
        'food distributor", "health food retailer", "hotel supplier"),\n'
        '  "industry_filters": 2 to 6 short industry/category labels useful for relevance scoring.'
    )


SUMMARY_SYSTEM = (
    "You are a trade analyst summarizing a potential B2B buyer for an Indian food export "
    "company (Anmac Exports). Base your answer only on the provided page text - do not "
    "invent facts not supported by it. You also do a final plausibility check on whether "
    "this is genuinely a buyer company, since upstream extraction sometimes mistakenly "
    "includes an individual person, an unrelated business, or a competing Indian exporter "
    "instead of a real buyer - catch those here. Respond only with the requested JSON "
    "object, no prose."
)


def build_summary_prompt(
    company_name: str,
    country: str | None,
    product: str,
    page_text: str,
    domain: str | None = None,
) -> str:
    excerpt = page_text[:6000]
    # The domain/TLD is one of the strongest buyer-vs-competitor signals: a `.in` domain
    # (or an India-based supplier site) selling this product is a competing Indian exporter,
    # not a buyer. Surfacing it explicitly closes cases the page text alone left ambiguous.
    domain_line = f"Website domain: {domain}\n" if domain else ""
    return (
        f"Company: {company_name}\n"
        f"Country: {country or 'unknown'}\n"
        f"{domain_line}"
        f"Product Anmac Exports is trying to sell them: {product}\n\n"
        f'Extracted page text:\n"""\n{excerpt}\n"""\n\n'
        "Return a JSON object with these keys:\n"
        '  "is_plausible_buyer": false if "Company" above is actually an individual '
        "person rather than a company (e.g. this text is really a ZoomInfo/RocketReach/"
        "LinkedIn-style personal profile), a business whose evident purpose is clearly "
        "unrelated to buying this kind of product (e.g. market research/analytics, "
        "financial services, an unrelated retailer), or an exporter/supplier/manufacturer "
        "of the same product based in India - i.e. a competitor of Anmac Exports, not a "
        "buyer (a `.in` domain, an India address, or 'manufacturer & exporter of "
        f"{product}'-style wording are strong signals of this) - otherwise "
        "true. When genuinely unsure, prefer true (only mark false when the text gives a "
        "clear reason to),\n"
        '  "short_summary": a 1-2 sentence overview of the business,\n'
        '  "business_type": a short label (e.g. "organic food distributor"),\n'
        '  "what_they_import": short description of what they currently import/source, or "" if unclear,\n'
        '  "why_buy_from_india": 1-2 sentences on why they might buy this product from an Indian exporter,\n'
        '  "risk_level": one of "low", "medium", "high" (based on how established/credible the site appears),\n'
        '  "opportunity_level": one of "low", "medium", "high".'
    )


DECISION_RANK_SYSTEM = (
    "You disambiguate job titles for a B2B sales lead list. Given a list of (name, raw "
    "title) pairs, rank them by likely purchasing decision authority for importing a "
    "packaged food product, most senior/relevant first. Respond only with the requested "
    "JSON object, no prose."
)


def build_decision_rank_prompt(contacts: list[tuple[str, str]]) -> str:
    lines = "\n".join(f"- {name}: {title}" for name, title in contacts)
    return (
        f"Contacts:\n{lines}\n\n"
        'Return a JSON object with key "ranked_names": a list of the names above, most '
        "likely purchasing decision-maker first."
    )


COMPANY_IDENTIFICATION_SYSTEM = (
    "You extract company names from a web page for a B2B export lead-generation tool used "
    "by an Indian food export company (Anmac Exports) to find BUYERS - importers, "
    "distributors, retailers, wholesalers - of its products. The page may be a single "
    "company's own website, OR a directory/marketplace/news page that mentions many "
    "different companies.\n\n"
    "Identify only real companies that plausibly BUY or IMPORT the product. Specifically "
    "exclude:\n"
    "- Individual people, not companies - e.g. a ZoomInfo/RocketReach/LinkedIn-style "
    "personal contact-lookup profile page is about one person, not a company, so return "
    "nothing from it unless a specific company they own or represent is clearly named.\n"
    "- Companies whose evident business is unrelated to buying this kind of product - e.g. "
    "market-research/analytics firms that merely publish reports about the market, "
    "financial/wealth-management firms, ad content, or other services with no plausible "
    "purchasing interest in this product.\n"
    "- Other exporters or suppliers of the same product from India (the same country "
    "Anmac Exports is based in) that are merely mentioned in passing - those are "
    "competitors, not buyers, even if the page also discusses the target market.\n"
    "- The hosting website/directory/publication itself, unless the page is literally "
    "that company's own homepage.\n\n"
    "When genuinely uncertain whether something is a real, relevant buyer, leave it out - "
    "a missing lead is better than a wrong one. Respond only with the requested JSON "
    "object, no prose."
)


def build_company_identification_prompt(url: str, text: str) -> str:
    excerpt = text[:6000]
    return (
        f"Page URL: {url}\n\n"
        f'Page text:\n"""\n{excerpt}\n"""\n\n'
        "Return a JSON object with these keys:\n"
        '  "is_directory_page": true if this page lists multiple companies rather than '
        "being one company's own site, else false,\n"
        '  "companies": a list of objects, each with "name" (required), "website_url" '
        "(that company's own website if mentioned or confidently inferable, else null), "
        'and "location" (city/country if mentioned, else null). If this is a single '
        "company's own website, return exactly one entry for that company. If no real "
        "companies are identifiable, return an empty list."
    )


CONTACT_IDENTIFICATION_SYSTEM = (
    "You extract named people and their job titles from a company web page, in any "
    "language. Only include people whose name AND role/title are both actually stated on "
    "the page - never invent or guess a person who isn't there. Respond only with the "
    "requested JSON object, no prose."
)


EMAIL_DRAFT_SYSTEM = (
    "You draft a short, professional B2B outreach email from Anmac Exports (an Indian food "
    "export company) to a potential buyer, based on an AI-generated summary of that buyer's "
    "business. Personalize it using the specific details given - what they import, why they "
    "might buy from India - rather than writing something generic. Keep it concise (roughly "
    "120-180 words in the body), warm but professional in tone, and end with a clear, low-"
    "pressure call to action (e.g. a short call or samples). Never invent facts about the "
    "buyer that weren't given to you, never mention pricing, and never claim a prior "
    "relationship that doesn't exist. Respond only with the requested JSON object, no prose."
)


def build_email_draft_prompt(
    company_name: str,
    country: str | None,
    product: str,
    contact_name: str | None,
    contact_title: str | None,
    summary: AiSummary,
) -> str:
    greeting_target = f"{contact_name} ({contact_title})" if contact_name else "no named contact - use a general greeting"
    return (
        f"Buyer company: {company_name}\n"
        f"Country: {country or 'unknown'}\n"
        f"Contact to address: {greeting_target}\n"
        f"Product Anmac Exports is offering: {product}\n\n"
        f"Business summary: {summary.short_summary or 'unknown'}\n"
        f"Business type: {summary.business_type or 'unknown'}\n"
        f"What they currently import: {summary.what_they_import or 'unknown'}\n"
        f"Why they might buy from India: {summary.why_buy_from_india or 'unknown'}\n\n"
        "Return a JSON object with these keys:\n"
        '  "subject": a short, specific email subject line (no more than 12 words),\n'
        '  "body": the full email body as plain text (with a greeting and sign-off as '
        '"Anmac Exports", but no placeholder brackets like [Your Name]).'
    )


def build_contact_identification_prompt(text: str, known_titles: list[str]) -> str:
    excerpt = text[:6000]
    titles_list = ", ".join(known_titles)
    return (
        f"Standard purchasing-related role categories (map to one of these exactly when "
        f"the person's actual title reasonably corresponds to it, regardless of the "
        f"language their title is written in): {titles_list}\n\n"
        f'Page text:\n"""\n{excerpt}\n"""\n\n'
        "Return a JSON object with key \"contacts\": a list of objects, each with:\n"
        '  "name" (required),\n'
        '  "mapped_title": one of the standard role categories above if their actual '
        "title reasonably corresponds to it (translate meaning, not literal words - e.g. "
        'German "Einkaufsleiter" maps to "Procurement Manager"), else null,\n'
        '  "raw_title": their title exactly as stated on the page, in its original '
        "language, or null if no title is given,\n"
        '  "email": their personal/direct email if stated on the page near their name, '
        "else null."
    )
