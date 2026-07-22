"""Static, non-user-editable configuration: product list, decision-maker title ranking,
lead-scoring weights, keyword lexicons, and approximate API pricing used for budget estimates.

Values here are safe to tune without touching business logic elsewhere in the app.
"""

from __future__ import annotations

APP_NAME = "ATI"
APP_DISPLAY_NAME = "Anmac Trade Intelligence"
ORG_NAME = "AnmacExports"

# --- Products -----------------------------------------------------------------

FIXED_PRODUCTS: list[str] = [
    "Millets",
    "Millet Products",
    "Foxnuts (Makhana)",
    "Indian Spices",
    "Saffron",
    "Rice",
    "Dried Oyster Mushrooms",
    "Morel Mushrooms",
    "Edible Cups",
    "Areca Leaf Plates",
]
CUSTOM_PRODUCT_LABEL = "Custom..."

# --- Geography ------------------------------------------------------------------

WORLDWIDE_LABEL = "Worldwide"
# Coarse regions used to fan a "Worldwide" search out into a handful of bounded sub-queries
# rather than one unbounded global query (keeps the pre-run cost estimate meaningful).
WORLDWIDE_REGIONS: list[str] = [
    "North America",
    "Europe",
    "Middle East",
    "Asia Pacific",
    "Africa",
    "South America",
]

# --- Decision-maker title ranking ------------------------------------------------
# Lower index = more senior / higher purchase-decision likelihood. Used by
# ati.core.extraction.DecisionMakerMatcher to compute contacts.title_rank.

TITLE_RANK: list[str] = [
    "Procurement Manager",
    "Senior Buyer",
    "Strategic Sourcing Manager",
    "Purchase Manager",
    "Purchasing Manager",
    "Import Manager",
    "Category Manager",
    "Sourcing Manager",
    "Buying Manager",
    "Supply Chain Manager",
    "Supply Chain Head",
    "Purchasing Director",
    "Owner",
    "Managing Director",
    "CEO",
    "Founder",
]

# Alternate real-world phrasings mapped to a canonical TITLE_RANK entry for matching.
TITLE_SYNONYMS: dict[str, str] = {
    "head of procurement": "Procurement Manager",
    "procurement lead": "Procurement Manager",
    "procurement officer": "Procurement Manager",
    "senior purchaser": "Senior Buyer",
    "lead buyer": "Senior Buyer",
    "head of sourcing": "Strategic Sourcing Manager",
    "global sourcing manager": "Strategic Sourcing Manager",
    "import & export manager": "Import Manager",
    "import/export manager": "Import Manager",
    "trade manager": "Import Manager",
    "category lead": "Category Manager",
    "head of category": "Category Manager",
    "supply chain director": "Supply Chain Head",
    "head of supply chain": "Supply Chain Head",
    "vp procurement": "Purchasing Director",
    "vp of purchasing": "Purchasing Director",
    "director of purchasing": "Purchasing Director",
    "co-founder": "Founder",
    "cofounder": "Founder",
    "chief executive officer": "CEO",
    "managing partner": "Managing Director",
    "general manager": "Managing Director",
    "proprietor": "Owner",
}

# --- Lead scoring weights (must sum to 100) --------------------------------------
# Rebalanced toward what the tool is actually used for: cold-emailing/calling a named
# decision-maker at a well-matched buyer in a specific target country. Contact
# reachability (verified_contact), decision-maker availability, and geographic fit were
# raised; the softer "how established is this site" signals (size/recency/website quality/
# international presence) were trimmed to fund it. Still 11 factors summing to 100.
DEFAULT_WEIGHTS: dict[str, float] = {
    "buying_potential": 15,
    "industry_match": 13,
    "import_activity": 12,
    "decision_maker_availability": 14,
    "verified_contact": 14,   # now reachability-tiered (verified email > email > phone/WhatsApp)
    "company_size_signal": 6,
    "international_presence": 6,
    "website_quality": 4,
    "recency": 3,
    "geographic_fit": 9,       # raised: "deep in a few target countries" makes wrong-country a real penalty
    "product_match": 4,
}
assert sum(DEFAULT_WEIGHTS.values()) == 100, "DEFAULT_WEIGHTS must sum to 100"

# --- Keyword lexicons used by scoring + extraction heuristics --------------------

BUYING_POTENTIAL_KEYWORDS: list[str] = [
    "importer", "import", "wholesale", "wholesaler", "distributor", "buyer",
    "sourcing", "procurement", "purchasing", "supplier of", "we supply",
    "trade partner", "b2b", "bulk order", "private label",
]

IMPORT_ACTIVITY_PHRASES: list[str] = [
    "we import", "supplier of", "sourced from", "imported from", "direct trade",
    "ethically sourced", "our suppliers", "supply partners", "global sourcing",
]

CERTIFICATION_KEYWORDS: list[str] = [
    "usda organic", "eu organic", "fair trade", "iso 9001", "iso 22000", "haccp",
    "fda registered", "brc certified", "fssc 22000", "non-gmo", "kosher", "halal",
]

INTERNATIONAL_PRESENCE_PHRASES: list[str] = [
    "we ship to", "export to", "international shipping", "worldwide delivery",
    "available in", "global distribution", "our markets", "countries we serve",
]

WEBSITE_QUALITY_NAV_HINTS: list[str] = [
    "about", "contact", "products", "team", "careers", "news", "sustainability",
]

# --- Contact enrichment ----------------------------------------------------------
# Role-based inboxes a company publishes (info@, sales@, ...) are a legitimate, usable
# outreach channel when no named decision-maker is found - and for a food exporter, an
# export@/import@/purchasing@ mailbox is a much warmer target than a generic info@.
# Lower index = more relevant/actionable; used to order and label anonymous role inboxes.
ROLE_INBOX_PRIORITY: list[str] = [
    "procurement", "purchasing", "buying", "import", "imports", "sourcing",
    "export", "exports", "trade", "sales", "b2b", "wholesale", "orders",
    "info", "contact", "office", "mail", "hello", "enquiry", "enquiries", "inquiry",
]

# Local language(s) worth searching in for a given target country, on top of English.
# Searching a market in its own language surfaces local buyers English queries miss and
# leads straight to the local-language contact page (Impressum/Kontakt/Contacto). Only a
# pragmatic subset of Anmac's likely target markets - extend as new markets are pursued.
LOCAL_LANGUAGE_BY_COUNTRY: dict[str, str] = {
    "germany": "German",
    "austria": "German",
    "switzerland": "German",
    "france": "French",
    "belgium": "French",
    "spain": "Spanish",
    "mexico": "Spanish",
    "italy": "Italian",
    "netherlands": "Dutch",
    "portugal": "Portuguese",
    "brazil": "Portuguese",
    "poland": "Polish",
    "japan": "Japanese",
    "saudi arabia": "Arabic",
    "united arab emirates": "Arabic",  # business is largely English here, but Arabic queries still help
    "qatar": "Arabic",
    "kuwait": "Arabic",
}

# Words that name a "contact us" / legal-imprint / team page in each language ATI searches.
# Fed into the deepen-contacts follow-up query so it targets the page most likely to carry
# a named buyer + email/phone, in the market's own language. German "Impressum" pages are
# especially valuable: German law requires them to list a company's contact details and
# managing director by name.
CONTACT_PAGE_TERMS_BY_LANGUAGE: dict[str, list[str]] = {
    "English": ["contact", "team", "about us", "our people", "management"],
    "German": ["impressum", "kontakt", "team", "über uns", "ansprechpartner"],
    "French": ["contact", "équipe", "à propos", "mentions légales"],
    "Spanish": ["contacto", "equipo", "quiénes somos", "aviso legal"],
    "Italian": ["contatti", "chi siamo", "il team"],
    "Dutch": ["contact", "team", "over ons"],
    "Portuguese": ["contato", "contacto", "equipe", "sobre nós"],
    "Polish": ["kontakt", "zespół", "o nas"],
    "Arabic": ["contact", "about", "team"],  # sites commonly expose English contact pages
    "Japanese": ["contact", "会社概要", "お問い合わせ"],
}

# ISO-3166 alpha-2 region hint for phonenumbers, so a locally-formatted number on a target
# country's page parses/normalizes to E.164 (+49..., +971...) reliably. Only the markets
# ATI is likely to target; unknown countries fall back to no region hint (E.164 only).
COUNTRY_TO_PHONE_REGION: dict[str, str] = {
    "germany": "DE", "austria": "AT", "switzerland": "CH", "france": "FR",
    "belgium": "BE", "spain": "ES", "italy": "IT", "netherlands": "NL",
    "portugal": "PT", "poland": "PL", "united kingdom": "GB", "ireland": "IE",
    "united states": "US", "canada": "CA", "mexico": "MX", "brazil": "BR",
    "united arab emirates": "AE", "saudi arabia": "SA", "qatar": "QA",
    "kuwait": "KW", "japan": "JP", "australia": "AU", "india": "IN",
    "singapore": "SG", "malaysia": "MY", "south africa": "ZA",
}

# Known B2B directory/marketplace/trade-data-aggregator domains: each lists many companies
# on one page rather than being any single company's own site. When AI-based company
# identification can't run (no OpenAI credit, budget exhausted, etc.), pages from these
# domains are skipped outright rather than mistakenly added as one "company" named after
# the directory's own page title - a missing lead beats a garbage one. This only applies
# to that no-AI fallback path; when AI is available these domains are still searched and
# mined for the real companies they list, per the app's normal extraction flow.
KNOWN_DIRECTORY_DOMAINS: frozenset[str] = frozenset({
    "volza.com", "eximpedia.app", "go4worldbusiness.com", "alibaba.com",
    "made-in-china.com", "tradeindia.com", "kompass.com", "europages.com",
    "usetorg.com", "exportgenius.in", "seair.co.in", "connect2india.com",
    "tridge.com", "importgenius.com", "panjiva.com", "ec21.com",
    "tradewheel.com", "globalsources.com", "b2brazil.com", "indiamart.com",
})

# --- AI (OpenAI) pricing & limits -------------------------------------------------
# Approximate USD per 1M tokens; used only to estimate/log spend for the budget guard.
# Update if OpenAI pricing changes - not load-bearing for correctness, only cost estimates.
OPENAI_MODEL_PRICES: dict[str, dict[str, float]] = {
    "gpt-4o-mini": {"input": 0.15, "output": 0.60},
    "gpt-4o": {"input": 2.50, "output": 10.00},
}
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"

AI_MAX_TOKENS: dict[str, int] = {
    "query_expansion": 300,
    "summary": 400,
    "decision_rank": 150,
    "company_identification": 600,  # directory pages can name several companies at once
    "contact_identification": 400,  # language-agnostic fallback when regex title matching finds nothing
    "email_draft": 350,  # outreach extension: subject + ~150-word body
}

# --- Connector pricing/limits (approximate; used for pre-run cost estimates) -----

TAVILY_FREE_CREDITS_PER_MONTH = 1000
TAVILY_COST_PER_CREDIT_USD = 0.008
TAVILY_DEFAULT_CALLS_PER_DAY = 100

GOOGLE_PLACES_COST_PER_CALL_USD = 0.017
GOOGLE_PLACES_DEFAULT_CALLS_PER_DAY = 0  # disabled unless the user explicitly enables + configures it

# --- Budget & cache defaults -------------------------------------------------------

# Raised from the initial $1.00 once real usage showed that reliable company-name
# extraction (one AI call per page) plus a targeted contact-page fetch per company
# (one extra Tavily search + extract) meaningfully improve lead quality and need the
# headroom - still well inside the overall $0-30/month target.
DEFAULT_DAILY_BUDGET_USD = 2.50
DEFAULT_MAX_RESULTS_PER_SEARCH = 50
DEFAULT_DEDUP_FUZZY_THRESHOLD = 88
DEFAULT_TELEGRAM_ALERT_SCORE_THRESHOLD = 75.0

CACHE_TTL_DAYS: dict[str, int] = {
    "query_expansion": 30,
    "summary": 14,
    "search_result": 7,
    "mx_lookup": 30,
    "email_draft": 3,  # short TTL - the email_drafts table row is the durable copy
}

# --- Theming ------------------------------------------------------------------

THEME_LIGHT = "light"
THEME_DARK = "dark"
DEFAULT_THEME = THEME_DARK

# --- Company/contact status values ------------------------------------------------

COMPANY_STATUSES: list[str] = ["new", "reviewed", "contacted", "archived"]
