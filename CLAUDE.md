# CLAUDE.md — Anmac Trade Intelligence (ATI)

Guidance for working in this repo. ATI is an internal PySide6 desktop app (plus a
companion Telegram bot) that discovers, scores, and summarizes potential international
buyers for Anmac Exports, using Tavily for web search/content and OpenAI for AI features.
See `README.md` for what the product does and why certain things (LinkedIn scraping,
customs databases, purchased/guessed emails, SMTP verification) are deliberately out of
scope.

## Architecture rules

**Layering is one-directional: `connectors → core → ai → orchestration → gui/telegram_bot`.**
Lower layers must never import from higher ones.

- `ati/core/models.py` is the shared vocabulary (plain dataclasses: `Company`, `Contact`,
  `SourceRecord`, `AiSummary`, `ScoreBreakdown`, etc.). It has **zero dependencies** on Qt,
  SQLite, or any SDK — that's what keeps `ati/orchestration/search_pipeline.py`
  unit-testable and front-end-agnostic. Never import `PySide6` or `openai`/`tavily`
  clients into `models.py`.
- `ati/orchestration/search_pipeline.py::SearchPipeline` is the **single pipeline**. The
  GUI's `SearchWorker` (QThread) and the Telegram bot's `/search` handler both drive the
  exact same `SearchPipeline.run()` — do not fork pipeline logic per front-end. Build a
  pipeline via `ati/orchestration/factory.py::build_pipeline()`, the one shared
  construction point (reads current settings/secrets/budget fresh on every call).
- **Every irreversible/costly action is gated by `BudgetGuard`** (`ati/connectors/base.py`).
  It is a single shared, lock-protected instance so GUI- and Telegram-triggered searches
  draw from the same daily spend cap. New connectors or AI calls must check the budget
  guard before spending; never bypass it "just for a quick test" against the real app —
  use a temp DB (see Testing) instead.
- **Regex-first, AI-fallback** is the standing pattern for extraction (see
  `ati/core/extraction.py`, `ati/orchestration/search_pipeline.py::_populate_contacts_with_ai_fallback`).
  Cheap deterministic extraction runs first; an AI call only fires when the cheap path
  finds nothing. When adding new extraction, follow this pattern rather than defaulting to
  AI-first — it's what keeps the app inside its $0–30/month budget.
- **AI calls are cached by content-hash** via `ati/ai/cache.py::AiCache`, keyed only on
  input content — **not** on prompt version. If you change a prompt in
  `ati/ai/prompts.py`, old cached responses for identical input text will still be served.
  When verifying a prompt change end-to-end, clear the relevant `ai_cache` rows first
  (`DELETE FROM ai_cache WHERE operation = '<op>'`) or you'll be looking at stale output
  and misdiagnose the fix as not working.
- **Piggyback new AI checks onto existing calls when possible** instead of adding a new API
  round-trip. Precedent: `AiSummary.is_plausible_buyer` was added as an extra field on the
  existing `summarize_company()` JSON response rather than a separate validation call —
  same pattern to follow for future "one more cheap check" additions.
- **Secrets never touch the `settings` table or plaintext config.** `ati/config/secrets.py`
  wraps the OS keyring (`keyring` package), with a `cryptography.Fernet` fallback store
  only when no OS keyring backend is available. `ati/config/env_loader.py::seed_from_env_file`
  is a one-time convenience path (reads `.env`, writes into the keyring) — it is not an
  alternate secrets store. Never add a code path that reads API keys from `.env` at
  runtime instead of the keyring.
- **Every collected `Contact`/`Company` fact keeps `SourceRecord` provenance** (connector,
  URL, fetch time). This isn't optional plumbing — it's the EU-compliance traceability
  story described in the README. Don't add a data path that persists contact info without
  a linked source.
- **Schema changes need an additive migration, not just a `schema.sql` edit.** `schema.sql`
  uses `CREATE TABLE IF NOT EXISTS`, so it never alters a table that already exists in a
  user's live `ati.db` (which holds real leads). Adding a column is a **5-touch change** —
  miss one and it breaks at runtime, not at import:
  1. `schema.sql` (for fresh databases),
  2. an idempotent entry in `DatabaseManager._apply_migrations` (guarded by `PRAGMA
     table_info`, indexed by position `row[1]` not `row["name"]` so it works without a Row
     factory) for existing databases,
  3. the `models.py` dataclass field,
  4. the matching `*Repository` SELECT/`_row_to_*` (use `row["col"] if "col" in row.keys()
     else None` so a not-yet-migrated read can't crash),
  5. **every** INSERT that writes the table. `contacts` has **two** INSERTs — `add_contact`
     *and* `replace_all_for_company` — and the pipeline persists through
     `replace_all_for_company`. A `whatsapp` change that updated only the first passed the
     unit tests but failed live with *"Incorrect number of bindings supplied. The statement
     uses 12, and there are 13 supplied"*. When you touch one INSERT, grep for the others
     (`grep -n "INSERT INTO <table>"`) and update the column list, the `VALUES (?,...)`
     placeholder count, and the param tuple together. See the `contacts.whatsapp` migration.
- **`DatabaseManager` hands out one SQLite connection per thread** (WAL mode). The GUI
  thread, any `SearchWorker` QThread, and the Telegram bot's own event-loop thread can all
  touch the DB concurrently — never share a connection object across threads; always go
  through `DatabaseManager`.
- **Qt layout gotcha (recurring bug class in this repo):** a `QVBoxLayout`/`QHBoxLayout`
  item with no explicit stretch factor can absorb leftover space unpredictably (it hit a
  title `QLabel` in both `dashboard_page.py` and `results_page.py`, producing a large empty
  gap). When adding a new page/layout with one clearly-primary content widget, give it an
  explicit stretch factor (`layout.addWidget(w, 1)` / `addLayout(l, 1)`) rather than
  relying on Qt's default.
- **Qt widget removal gotcha:** `takeAt()` + `deleteLater()` alone does not immediately
  detach a widget visually — it stays rendered at its stale position until Qt processes
  the deferred deletion. If a layout gets rebuilt more than once (e.g. `refresh()` called
  from both `__init__` and a nav-change signal), call `widget.setParent(None)` before
  `deleteLater()` to avoid duplicate/ghost widgets. See `dashboard_page.py::refresh()`.
- **Extension points, not stub code.** Beyond-current-scope features attach via
  `ati/extensions/base.py::ExtensionModule` and the named pipeline hooks (`post_scoring`,
  `post_summary`, `post_persist`, `pre_export`) registered through
  `ati/orchestration/hooks.py::PipelineHooks` — never by editing core files. `crm.py` is
  the reference example: it created its own table, stored its own settings under
  extension-prefixed keys in the generic `settings` table, and added a sidebar page, with
  zero changes to `data/schema.sql`, `config/settings.py`, or any `gui/pages/*`. Don't add
  speculative stub modules for features nobody's asked to build yet — extend
  `extensions/README.md` instead.
- **`post_scoring`/`post_summary` fire before persistence — `company.id` is `None` there.**
  Only `post_persist` (added for the CRM extension) is guaranteed to have a real
  `company.id`. Use it for anything that needs a foreign key into `companies`.
- **Vendor a small, permissively-licensed dataset rather than adding a heavy geo/mapping
  dependency.** The Dashboard world map (`ati/gui/widgets/world_map_chart.py`) needed real
  country-boundary polygons; `geopandas`/`shapely` + shapefiles and a WebEngine-based
  interactive map were both rejected as too heavy for this app's footprint and its
  unproven PyInstaller packaging story (`plotly-geo`, the one candidate pip package
  checked, turned out to be 35MB of *US-only* shapefiles — not a fit either way).
  `data/geo/world_countries.geojson` (177-country polygons, ~250KB, MIT-licensed, vendored
  from `python-visualization/folium`'s example data) and `data/geo/country_centroids.json`
  (a broader lat/lon lookup, since `Company.country` can be AI-extracted free text, not
  just the 66-country curated list) are the precedent — both loaded via
  `ati/utils/geo_data.py`. Check for a small plain-JSON/GeoJSON asset to vendor before
  reaching for a geo library on the next map-shaped feature.

## Naming conventions

- **Files/modules**: `snake_case.py`, one primary class or cohesive function group per
  file, named after its role (`search_pipeline.py`, `lead_table_model.py`,
  `company_extractor.py`) — not generic names like `utils.py` inside feature packages.
- **Classes**: `PascalCase`. Dataclasses in `core/models.py` are plain nouns (`Company`,
  `Contact`, `SourceRecord`); services/orchestrators use a role suffix (`SearchPipeline`,
  `DatabaseManager`, `BudgetGuard`, `RateLimiter`, `TelegramBotService`); Qt widgets use a
  `*Page`/`*View`/`*Model`/`*Dialog` suffix matching their Qt base
  (`DashboardPage`, `LeadTableView`, `LeadTableModel`, `ExportDialog`).
  Repositories are `<Entity>Repository` (`CompanyRepository`, `ApiUsageRepository`,
  `SettingsRepository`).
  Extracted-but-not-yet-persisted AI output types use an `Ai`/`Extracted` prefix
  (`AiSummary`, `ExtractedContact`, `CompanyMention`) to visually distinguish "AI just
  said this" from the merged/persisted `Company`/`Contact` shape.
- **Functions**: `snake_case`, verb-first (`identify_companies`, `summarize_company`,
  `expand_query`, `search_within_domain`). Async functions follow the same convention —
  no `_async` suffix; check the pipeline layer to know if a function is async.
- **Private/internal helpers**: leading underscore (`_extract_candidates`,
  `_score_persist_and_summarize`, `_fallback_expansion`, `_stat_card`). If a helper is
  only used within one module, keep it underscore-prefixed and module-local rather than
  exporting it.
- **Constants/config**: `SCREAMING_SNAKE_CASE` and centralized in
  `ati/config/constants.py` — title ranks, scoring weights, keyword lexicons, AI token
  caps, budget defaults, cache TTLs. Don't inline a magic threshold/list in business logic
  if it's the kind of value a non-engineer might reasonably want to tune later; add it to
  `constants.py` instead, with a comment explaining what it controls.
- **`*_at` fields**: ISO-8601 UTC strings via `models.py::utc_now_iso()`, always this one
  helper — don't call `datetime.now()`/`datetime.utcnow()` directly elsewhere.
- **SQL/table names**: snake_case, plural table names matching `data/schema.sql`
  (`companies`, `contacts`, `sources`, `searches`, `search_results`, `settings`,
  `api_usage_log`, `search_cache`, `ai_cache`, `mx_cache`).
- **Tests**: `tests/test_<module_or_feature>.py`, mirroring the thing under test
  (`test_scoring.py` ↔ `core/scoring.py`, `test_company_extraction.py` ↔
  `ai/company_extractor.py`). Fixture-style mock builders are named
  `_mock_openai_client_by_operation()` / `_mock_openai_client()` — prefer extending an
  existing shared mock helper over writing a new one-off mock in a new test file.

## Test expectations

- **Framework**: pytest, `asyncio_mode = "auto"` (see `pyproject.toml`) — async test
  functions need no `@pytest.mark.asyncio` decorator.
- **No live network calls in the test suite, ever.** Mock `openai`/Tavily clients with
  `unittest.mock.AsyncMock`/`MagicMock` (or `responses` for the sync `requests`-based
  Google Places connector). If a mock stands in for an OpenAI client, set
  `client.model = "gpt-4o-mini"` explicitly (a bare `MagicMock` there breaks SQLite
  parameter binding when the model name gets logged into `ai_cache`).
- **DB tests use a real temp-file SQLite DB, not `:memory:`.** Use the `db` fixture in
  `tests/conftest.py` (`DatabaseManager(db_path=tmp_path / "test_ati.db")`) —
  `:memory:` databases aren't shared across `DatabaseManager`'s per-thread connections, so
  they silently break multi-connection test scenarios.
- **A persistence test must exercise the path the pipeline actually uses.** Contacts are
  saved via `ContactRepository.replace_all_for_company` (not `add_contact`), so a
  column-level change tested only through `add_contact` can pass while the live path
  crashes — exactly how the `whatsapp` binding bug slipped through. When you change a
  table's columns, add/extend a test that round-trips through the same repository method
  the pipeline calls.
- **Test domains must use real public-suffix TLDs** (`.com`, `.org`, `.net`) — `tldextract`
  won't recognize placeholder TLDs like `.example`/`.test`, and a domain-parsing assertion
  will fail for reasons unrelated to the actual code under test.
- **Scoring, dedup, extraction, and export logic must be pure-function testable** — no Qt,
  no real HTTP, no real OpenAI. If a new feature can't be tested without spinning up
  `QApplication` or hitting a real API, that's a sign the logic belongs one layer lower
  (in `core/` or `ai/`), with only a thin adapter left in `gui/` or `connectors/`.
- **Regression tests belong with the exact garbage input observed**, not just idealized
  cases — e.g. `test_extraction.py` encodes real malformed strings previously seen in live
  output (`aln@ura.de`-style fragments, `.html`-suffixed emails). When you fix a
  data-quality bug found via live testing, add the literal offending string as a test
  case, not a paraphrase of it.
- **GUI changes should be visually verified**, not just type-checked. This repo has no
  display; render offscreen (`QT_QPA_PLATFORM=offscreen`) and use `widget.grab()` to
  capture a screenshot for comparison before/after a layout or theme change — see the
  Qt layout/widget-removal gotchas above, both of which were only caught this way.
- **Color-encoding correctness needs an assertion, not just a screenshot.** A screenshot
  only catches a color regression if you notice it by eye; it won't catch a future edit
  that silently flips a ramp's direction, since both directions still *look* like a valid
  gradient. `WorldMapChart`'s score color ramp deliberately reverses between light/dark
  themes (see `_score_colormap`'s "flips anchor" comment) —
  `tests/test_world_map_chart.py::test_higher_score_is_darker_in_light_theme_and_lighter_in_dark_theme`
  asserts the actual RGB relationship between two known data points in both themes. Follow
  this pattern (read back the rendered color/value, don't just eyeball a render) for any
  future sequential/diverging color encoding.
- **Run before considering a change done**: `pytest` (full suite) for anything touching
  `core/`, `ai/`, `orchestration/`, `connectors/`, or `export/`. `tests/test_gui_smoke.py`
  boots `MainWindow` offscreen and switches every page — extend it when adding a page so a
  broken constructor is caught in CI, but GUI *appearance* changes (layout/theme) still
  warrant a manual offscreen screenshot pass, which the smoke test doesn't check.
- **The Telegram auth gate has tests — keep them green.** `tests/test_telegram_auth.py`
  pins the single-user access rule (only the configured ID reaches a handler; unconfigured
  blocks everyone). It's the bot's only defense, so never loosen it without updating those
  tests to match the new intended behavior.

## Repo map

```
ATI/
├── main.py                     # Entry point. Boot order: logging → DB → .env seed →
│                                # PipelineHooks → Telegram bot → QApplication → MainWindow →
│                                # extension discovery. Read this first to see the full wiring.
├── requirements.txt / requirements-dev.txt
├── README.md                   # Product scope, what's deliberately NOT built, compliance note
├── pyproject.toml              # pytest config (asyncio_mode=auto), black/ruff config
├── data/
│   ├── schema.sql               # Full SQLite DDL — source of truth for table/column names
│   └── geo/
│       ├── countries.json        # 66-country curated list (name/iso2/states) for the GeoSelector
│       ├── country_centroids.json  # ~180-country lat/lon lookup for the Dashboard world map
│       │                            # (broader than countries.json - Company.country can be free text)
│       └── world_countries.geojson # Vendored country-boundary polygons (177 countries, MIT-
│                                    # licensed, from folium's example data) - the map's background layer
├── packaging/
│   ├── ati.spec                 # PyInstaller spec (Windows .exe build, not yet run — no Windows box yet)
│   └── build_instructions.md
├── ati/
│   ├── config/
│   │   ├── constants.py         # SCREAMING_SNAKE_CASE tunables: products, title ranks,
│   │   │                        # scoring weights, keyword lexicons, AI token caps, budget/cache defaults
│   │   ├── settings.py          # AppSettings — user-editable, persisted in the `settings` table
│   │   ├── secrets.py           # keyring-backed secret storage (+ Fernet fallback)
│   │   └── env_loader.py        # One-time `.env` → keyring seeding convenience path
│   ├── core/                    # Qt/SDK-agnostic domain layer
│   │   ├── models.py            # Shared dataclasses (Company{.is_reachable}, Contact{.whatsapp}, ...)
│   │   ├── db.py                # DatabaseManager — per-thread connections (WAL) + _apply_migrations
│   │   ├── repository.py        # CompanyRepository (stats()/stats_by_country() for the Dashboard) /
│   │   │                        # ContactRepository (2 INSERTs!) / ApiUsage / Settings
│   │   ├── dedup.py              # Domain-first, then rapidfuzz name-based merge
│   │   ├── scoring.py            # 11-factor weighted score; verified_contact is reachability-tiered
│   │   ├── extraction.py         # Email/Phone(E.164 via phonenumbers)/WhatsApp extractors,
│   │   │                         # DecisionMakerMatcher, role_inbox_priority/label helpers
│   │   └── email_verify.py       # Syntax + MX-only verification (never SMTP, never sends mail)
│   ├── connectors/               # External data sources
│   │   ├── base.py               # SearchConnector ABC, RateLimiter, BudgetGuard, retry policy
│   │   ├── registry.py           # ConnectorRegistry
│   │   ├── tavily_search.py      # Primary connector: search() + search_within_domain()
│   │   ├── content_fetcher.py    # Tavily Extract wrapper for deep single-URL fetches
│   │   └── google_places.py      # Optional, off by default (costly per call)
│   ├── ai/                       # OpenAI-backed feature layer
│   │   ├── client.py              # OpenAI wrapper + usage/cost logging
│   │   ├── cache.py                # AiCache — content-hash keyed (NOT prompt-version keyed)
│   │   ├── prompts.py              # All system/user prompt builders, one place per operation
│   │   ├── query_expander.py       # expand_query() (+ local-language queries per target country),
│   │   │                           # local_language_for()
│   │   ├── company_extractor.py    # identify_companies() — classifies directory vs. single-company pages
│   │   ├── contact_extractor.py    # identify_contacts() — language-agnostic AI fallback
│   │   ├── summarizer.py           # summarize_company() — is_plausible_buyer validation, domain-aware
│   │   └── decision_maker_ranker.py
│   ├── orchestration/             # Pure asyncio glue — no Qt import allowed here
│   │   ├── search_pipeline.py      # SearchPipeline — the one pipeline every front-end drives
│   │   ├── factory.py              # build_pipeline() — single construction point
│   │   ├── hooks.py                # PipelineHooks — post_scoring/post_summary/post_persist/pre_export hook bus
│   │   ├── events.py               # ProgressEvent stream (GUI worker + Telegram notifier both subscribe)
│   │   └── worker.py               # QThread bridge: runs SearchPipeline off the Qt main thread
│   ├── gui/
│   │   ├── app.py                  # MainWindow: sidebar + QStackedWidget
│   │   ├── pages/                  # dashboard_page (stat cards + 3 charts + world map), search_page,
│   │   │                            # results_page, history_page, settings_page
│   │   ├── widgets/                 # lead_table_model/view, progress_panel, product_selector,
│   │   │                            # geo_selector, export_dialog,
│   │   │                            # charts.py (BaseChart + ScoreHistogram/TopCountriesBar/
│   │   │                            #   SourceBreakdownPie - matplotlib canvases re-themed via
│   │   │                            #   theme_manager.chart_palette),
│   │   │                            # world_map_chart.py (WorldMapChart(BaseChart) - country
│   │   │                            #   outlines + score/count/verified-% bubbles, hover tooltip)
│   │   └── theme/                   # theme_manager, light.qss, dark.qss
│   ├── export/                     # excel_exporter, csv_exporter, json_exporter, columns.py
│   ├── telegram_bot/                # bot.py (lifecycle), handlers.py (/search /status /leads /help),
│   │                                # notifier.py (proactive score-threshold alerts), auth.py (single chat-id gate)
│   ├── extensions/                  # base.py (ExtensionModule ABC), registry.py, README.md
│   │   ├── crm.py                   # Phase 2, shipped: pipeline tracking (own crm_pipeline
│   │   │                            # table, auto-add via post_persist, "Pipeline" sidebar page).
│   │   │                            # Follow-up date is reminder-backed - see reminders.py below.
│   │   ├── email_draft.py           # Phase 3, shipped: AI outreach-email drafting (own
│   │   │                            # email_drafts table, no pipeline hook, "Outreach" sidebar page)
│   │   ├── reminders.py             # Phase 4, shipped: follow-up reminders (own lead_reminders
│   │   │                            # table, many-per-company, auto-suggest via post_persist,
│   │   │                            # "Reminders" sidebar page). Wired to crm.py: PipelinePage's
│   │   │                            # follow-up field reads/writes get_earliest_pending()/
│   │   │                            # set_or_create_earliest() here instead of owning its own
│   │   │                            # date; Reminders' table shows each lead's CRM stage. See
│   │   │                            # "Cross-extension dependencies" in README.md for how the
│   │   │                            # two-way import/registration-order-independence is handled.
│   │   └── README.md                # documents remaining candidates (quotation/WhatsApp/tariff/etc.) — no stub code
│   └── utils/                       # logging_setup, text_utils, http_client,
│                                    # geo_data (loads data/geo/*.json + .geojson - GeoSelector's
│                                    #   country/state list, world-map centroids + name aliases,
│                                    #   and the vendored country-boundary polygons)
└── tests/                          # pytest, asyncio_mode=auto, conftest.py has the `db` fixture
```

## Environment / operational notes

- Real secrets live in `.env` at **`ATI/.env`** (this directory — not the parent
  `Anmac Export/` folder; that's a mistake that's happened before and silently makes the
  app look unconfigured). `.env` is gitignored; `.env.example` documents the expected keys.
- `keyring` writes to the **real OS keychain** on this Mac (no fallback-store redirection
  even under a temp `HOME`/app-data-dir override) — never call
  `ati.config.secrets.set_secret()` with placeholder/test values against the real app; use
  a scoped test double or explicitly delete the test value afterward.
- Daily AI/Tavily spend is capped via `DEFAULT_DAILY_BUDGET_USD` in `constants.py`
  (currently $2.50) — if live verification runs look suspiciously cheap or stale, check
  whether `BudgetGuard` short-circuited real calls before assuming a code fix didn't work.
