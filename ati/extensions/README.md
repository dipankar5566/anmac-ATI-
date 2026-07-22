# Extension points

ATI's core (search pipeline, scoring, persistence, GUI, Telegram bot) is deliberately
closed for modification and open for extension: every future module listed in the original
project spec attaches through `ati.extensions.base.AppContext` and `ExtensionModule`
instead of requiring changes to core files. Phase 1 shipped **zero** real extensions; Phase
2 shipped CRM/pipeline tracking (`ati/extensions/crm.py`); Phase 3 shipped email-draft
outreach generation (`ati/extensions/email_draft.py`); Phase 4 shipped calendar/follow-up
reminders (`ati/extensions/reminders.py`) - this document describes how each shipped module
and each remaining candidate plug in.

## How it works

1. Drop a new file into `ati/extensions/` (e.g. `ati/extensions/crm.py`, `ati/extensions/email_draft.py`, `ati/extensions/reminders.py`) defining a class
   that subclasses `ati.extensions.base.ExtensionModule`.
2. `ati.extensions.registry.ExtensionRegistry.discover_and_register()` finds it
   automatically at startup (no registration list to edit) and calls `on_register(context)`.
3. Inside `on_register`, the extension uses the provided `AppContext` to:
   - `context.register_sidebar_page(label, widget_factory)` - add a page to the GUI sidebar.
   - `context.register_pipeline_hook(hook_name, callback)` - run code at a named point in
     `SearchPipeline` (see "Pipeline hooks" below).
   - `context.db` / `context.settings` - read/write the same SQLite database and settings
     the rest of the app uses.

## Cross-extension dependencies

CRM and Calendar/follow-up reminders (see below) reference each other's repository classes
directly - `ati.extensions.crm.PipelinePage`'s follow-up field reads/writes through
`ati.extensions.reminders.ReminderRepository`, and `ati.extensions.reminders.ReminderPage`
shows each lead's CRM stage via `ati.extensions.crm.CrmRepository`. Two things make this
safe:

- **Avoiding a circular import**: `crm.py` importing `reminders.py` at module level while
  `reminders.py` also imports `crm.py` at module level would be a real circular import at
  Python's module-load time. Both files instead import the other's class only inside
  `TYPE_CHECKING` (for type hints, never executed at runtime) and as a **local import inside
  `on_register()`** (deferred until the method is actually called, by which point Python has
  already finished loading whichever module triggered the call - see the comments at the top
  of each file for the exact reasoning).
- **Registration-order independence**: `ExtensionRegistry.discover_and_register()` iterates
  extension modules via `pkgutil` with no guaranteed order, so neither extension can assume
  the other's table already exists. Both `ensure_schema()` methods are idempotent
  (`CREATE TABLE IF NOT EXISTS`), so each extension's `on_register()` also builds and
  `ensure_schema()`'s the *other's* repository - cheap, side-effect-free if already created,
  and makes the integration work regardless of which one registers first.

A future extension that wants to reference an existing one's data should follow this same
pattern rather than assuming a particular load order.

## Pipeline hooks

`SearchPipeline` exposes named hook points extensions can attach callbacks to:

- `post_scoring` - runs after a company's lead score is computed, before persistence.
  `company.id` is **not yet set** at this point - don't use it to key a foreign-key table.
- `post_summary` - runs after the AI summary is generated for a company. Same caveat:
  still before persistence, so `company.id` is `None`.
- `post_persist` - runs after the company is upserted into `companies`; `company.id` is
  guaranteed set here. Use this (not `post_scoring`/`post_summary`) for anything that needs
  a real foreign key, e.g. auto-creating a record in an extension-owned table.
- `pre_export` - runs before a batch of companies is written out by an exporter.

## Candidate future modules and how they'd attach

- **CRM** (shipped, `ati/extensions/crm.py`) - attaches via `post_persist` to auto-create a
  pipeline record for companies at/above a configurable score threshold, and adds a
  "Pipeline" sidebar page tracking each lead through `new -> contacted -> replied ->
  negotiating -> won/lost` with notes and a follow-up date. Owns its own `crm_pipeline`
  table (created in `on_register`, `company_id UNIQUE REFERENCES companies(id) ON DELETE
  CASCADE` so deleting a lead from the core Leads page cleans up its pipeline record for
  free) - `companies`/`contacts` and `data/schema.sql` are untouched. Auto-add's on/off
  flag and threshold live in the generic `settings` table under extension-prefixed keys
  (`crm_auto_add_enabled`, `crm_auto_add_threshold`), editable from the Pipeline page
  itself - no `AppSettings`/Settings-page changes needed. A lead that doesn't clear the
  auto-add threshold can still be added manually via the Pipeline page's own search box.
  **The Pipeline page's follow-up date is not stored on `crm_pipeline` anymore** - it's a
  live view onto `ReminderRepository.get_earliest_pending()`/`set_or_create_earliest()` (see
  "Cross-extension dependencies" above and the Calendar/follow-up reminders entry below), so
  it's the same underlying data whether it's edited from the Pipeline page or the Reminders
  page. The `crm_pipeline.follow_up_date` column itself is still in the schema for any
  pre-existing data (never dropped, per the additive-only migration philosophy in
  `CLAUDE.md`) - a one-time backfill (`CrmExtension._migrate_legacy_follow_up_dates`,
  guarded by the `crm_followup_migrated_to_reminders` settings flag) copies any legacy value
  into `lead_reminders` exactly once, then the column is inert legacy data going forward.
- **Email generation** (shipped, `ati/extensions/email_draft.py`) - an "Outreach" sidebar
  page that drafts a personalized outreach email from a lead's existing AI summary
  (`Company.ai_summary_data`) via `ati.ai.client.OpenAIClient`, sharing the same budget
  guard as the rest of the app. Owns its own `email_drafts` table (`company_id UNIQUE
  REFERENCES companies(id) ON DELETE CASCADE`, same one-record-per-company shape as
  `crm_pipeline`) - no `data/schema.sql` changes. No pipeline hook: generation is
  user-triggered from the page itself (pick a lead, optionally pick a named contact,
  "Generate Draft"), not tied to a search event. The draft is fully editable and copyable
  from the page; there is no send capability at all, consistent with the app's "never send
  email" policy.
- **Quotation generator** - a sidebar page that reads Anmac's price list (its own data) and
  a selected company's country/product match to produce a PDF quote.
- **Document generator** - similar shape to the quotation generator; both are pure
  read-and-render against existing `companies` data, no core changes needed.
- **Trade compliance / tariff lookup** - would attach via `post_scoring` to annotate a
  company with an HS-code tariff estimate for the matched product+destination country,
  using its own connector implementing `ati.connectors.base.SearchConnector` (or a plain
  REST client) registered the same way Tavily/Google Places are.
- **Shipment tracking** - a sidebar page correlating with an external carrier API; entirely
  extension-owned data, linked to `companies.id` by foreign key from its own table.
- **WhatsApp integration** - a notification channel parallel to `ati.telegram_bot`,
  subscribing to the same `ProgressEvent` stream via `post_scoring`/`SearchFinished`.
- **Calendar / follow-up reminders** (shipped, `ati/extensions/reminders.py`) - a
  "Reminders" sidebar page listing follow-up reminders across all leads (not just ones in
  the CRM pipeline), sorted soonest/overdue first. Unlike CRM's single `follow_up_date` per
  pipeline stage, a lead can have several reminders over time in its own `lead_reminders`
  table (`company_id` is **not** unique here, unlike `crm_pipeline`/`email_drafts` -
  `ON DELETE CASCADE` still applies). Attaches via `post_persist` (not `post_scoring` as
  originally sketched below - `post_scoring` fires before persistence, so `company.id` is
  `None` there; see "Pipeline hooks" above) to auto-suggest one reminder for a lead scoring
  at/above a configurable threshold, skipping leads that already have a pending reminder so
  a lead resurfacing in a later search doesn't get spammed with duplicates. Auto-suggest's
  enabled flag, threshold, and days-ahead default all live in the generic `settings` table
  under extension-prefixed keys, editable from the Reminders page itself. **Wired to CRM**
  (see "Cross-extension dependencies" above): the Reminders table has a read-only "Stage"
  column showing each lead's CRM pipeline stage (`-` if it isn't in the pipeline), and
  `get_earliest_pending()`/`set_or_create_earliest()` are what the Pipeline page's own
  follow-up field reads/writes through - there's one source of truth for "when do I next
  follow up with this lead" instead of two separate, unsynced dates.
- **AI negotiation assistant / voice assistant / website chatbot** - each would be a new
  sidebar page (or, for the chatbot, a small local web server) calling `ati.ai.client.OpenAIClient`
  the same way `query_expander`/`summarizer` already do, sharing the same budget guard so
  spend stays under one daily cap.
- **Government/customs data connectors** (deferred from Phase 1 - see the main README's
  scope note) - would each be a `SearchConnector` subclass registered via
  `@register_connector("dgft")` / `@register_connector("eu_ted")` etc., requiring zero
  changes to `SearchPipeline` since it resolves connectors from the registry by name.

None of the remaining (not-marked-shipped) candidates above exist yet. This file is a design
reference for *how* to add them, not a promise of what's built - build one, base it on the
shapes described here, and adjust as needed once you're implementing it against real
requirements (as the Calendar/follow-up-reminders entry above did, correcting the originally
sketched `post_scoring` attachment point once it was actually implemented).
