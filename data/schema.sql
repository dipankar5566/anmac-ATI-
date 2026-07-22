-- Anmac Trade Intelligence (ATI) database schema.
-- Applied once at first launch by ati.core.db.DatabaseManager; safe to re-run (IF NOT EXISTS everywhere).
-- WAL journal mode is enabled by DatabaseManager at connection time, not here, so it applies per-connection.

PRAGMA foreign_keys = ON;

-- One row per de-duplicated company/lead. domain is the primary merge key (see ati.core.dedup).
CREATE TABLE IF NOT EXISTS companies (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    name                  TEXT NOT NULL,
    normalized_name       TEXT NOT NULL,
    domain                TEXT,
    website_url           TEXT,
    country               TEXT,
    state_region          TEXT,
    city                  TEXT,
    industry_tags         TEXT NOT NULL DEFAULT '[]',   -- JSON array of strings
    product_tags          TEXT NOT NULL DEFAULT '[]',   -- JSON array of matched product names
    company_size_signal   REAL,
    description           TEXT,
    ai_summary            TEXT,
    ai_summary_json        TEXT,                         -- {what_they_import, why_buy_from_india, risk_level, opportunity_level}
    lead_score            REAL NOT NULL DEFAULT 0,
    score_breakdown_json   TEXT,                          -- {factor_name: {raw, weight, contribution}, ...}
    status                TEXT NOT NULL DEFAULT 'new',    -- new / reviewed / contacted / archived
    notes                 TEXT,
    first_seen_at         TEXT NOT NULL,
    last_updated_at        TEXT NOT NULL,
    last_scraped_at        TEXT
);

-- Only one non-null-domain row per domain: this is the primary dedup guard at the DB level.
CREATE UNIQUE INDEX IF NOT EXISTS idx_companies_domain ON companies(domain) WHERE domain IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_companies_normalized_name ON companies(normalized_name);
CREATE INDEX IF NOT EXISTS idx_companies_country ON companies(country);
CREATE INDEX IF NOT EXISTS idx_companies_lead_score ON companies(lead_score);

-- Individual contacts found at a company: general mailboxes and named decision-makers alike.
CREATE TABLE IF NOT EXISTS contacts (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id                  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    name                        TEXT,
    title                       TEXT,
    title_rank                  INTEGER,                 -- index into config.constants.TITLE_RANK; lower = more senior; NULL if unmatched
    email                       TEXT,
    email_verified              INTEGER NOT NULL DEFAULT 0,
    email_verification_status   TEXT NOT NULL DEFAULT 'unknown',  -- valid / invalid / unknown / mx_fail
    email_verified_at           TEXT,
    phone                       TEXT,
    whatsapp                    TEXT,                    -- E.164 number published as a WhatsApp contact, else NULL
    source_url                  TEXT,
    is_decision_maker           INTEGER NOT NULL DEFAULT 0,
    created_at                  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_contacts_company_id ON contacts(company_id);
CREATE INDEX IF NOT EXISTS idx_contacts_email ON contacts(email);

-- Every raw page/result a company was discovered or enriched from. Preserved for provenance
-- (needed for GDPR traceability of any collected personal data - see README compliance note).
CREATE TABLE IF NOT EXISTS sources (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id        INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    connector_name    TEXT NOT NULL,
    source_url        TEXT NOT NULL,
    raw_snippet       TEXT,
    fetched_at        TEXT NOT NULL,
    http_status       INTEGER,
    content_hash      TEXT
);

CREATE INDEX IF NOT EXISTS idx_sources_company_id ON sources(company_id);

-- One row per search run, whether triggered from the desktop GUI or the Telegram bot.
CREATE TABLE IF NOT EXISTS searches (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    query_text             TEXT,
    product                TEXT,
    custom_product         TEXT,
    country                TEXT,
    state_region           TEXT,
    city                   TEXT,
    worldwide              INTEGER NOT NULL DEFAULT 0,
    expanded_query_json    TEXT,
    connectors_used        TEXT,                         -- JSON array
    started_at             TEXT NOT NULL,
    finished_at            TEXT,
    result_count           INTEGER NOT NULL DEFAULT 0,
    status                 TEXT NOT NULL DEFAULT 'running', -- running / completed / failed / cancelled
    notes                  TEXT,
    created_by             TEXT NOT NULL DEFAULT 'gui'     -- 'gui' or 'telegram'
);

CREATE INDEX IF NOT EXISTS idx_searches_started_at ON searches(started_at);

-- Join table: which companies came back for which search, and at what rank/score at the time.
CREATE TABLE IF NOT EXISTS search_results (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    search_id              INTEGER NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    company_id             INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    score_at_search        REAL,
    rank_in_results         INTEGER,
    matched_via_connector   TEXT,
    UNIQUE(search_id, company_id)
);

CREATE INDEX IF NOT EXISTS idx_search_results_search_id ON search_results(search_id);
CREATE INDEX IF NOT EXISTS idx_search_results_company_id ON search_results(company_id);

-- Generic key/value operational config (NOT for secrets - API keys live in the OS keyring, see config.secrets).
CREATE TABLE IF NOT EXISTS settings (
    key           TEXT PRIMARY KEY,
    value         TEXT NOT NULL,       -- JSON-encoded
    updated_at    TEXT NOT NULL
);

-- Every OpenAI/paid-connector call, used to enforce and display the daily/monthly budget cap.
CREATE TABLE IF NOT EXISTS api_usage_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp         TEXT NOT NULL,
    provider          TEXT NOT NULL,     -- openai / tavily / google_places
    operation         TEXT NOT NULL,     -- e.g. query_expansion, summarize_company, search, extract
    tokens_in         INTEGER NOT NULL DEFAULT 0,
    tokens_out        INTEGER NOT NULL DEFAULT 0,
    cost_estimate     REAL NOT NULL DEFAULT 0,
    success           INTEGER NOT NULL DEFAULT 1,
    error_message     TEXT,
    search_id         INTEGER
);

CREATE INDEX IF NOT EXISTS idx_api_usage_log_timestamp ON api_usage_log(timestamp);
CREATE INDEX IF NOT EXISTS idx_api_usage_log_provider ON api_usage_log(provider);

-- Cached connector search responses, keyed by a hash of (connector, query, params). Avoids repeat spend.
CREATE TABLE IF NOT EXISTS search_cache (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    cache_key         TEXT NOT NULL UNIQUE,
    connector_name    TEXT NOT NULL,
    response_json     TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    expires_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_search_cache_expires_at ON search_cache(expires_at);

-- Cached AI (OpenAI) responses, keyed by a hash of (operation, normalized input / content hash).
CREATE TABLE IF NOT EXISTS ai_cache (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    cache_key         TEXT NOT NULL UNIQUE,
    operation         TEXT NOT NULL,     -- query_expansion / summarize_company / rank_decision_makers
    response_json     TEXT NOT NULL,
    model_used        TEXT,
    created_at        TEXT NOT NULL,
    expires_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_cache_expires_at ON ai_cache(expires_at);

-- MX record lookup results, keyed by domain, so repeat email verifications don't re-query DNS.
CREATE TABLE IF NOT EXISTS mx_cache (
    domain        TEXT PRIMARY KEY,
    has_mx        INTEGER NOT NULL,
    checked_at    TEXT NOT NULL
);
