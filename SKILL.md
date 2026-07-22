# SKILL.md — Required Skills for Working on ATI

Operational techniques this project has needed repeatedly. Each is a discrete, repeatable
procedure — use the checklist as-is rather than reinventing it, since each one exists
because the naive approach silently produced wrong results at least once.

---

## 1. Offscreen GUI verification (screenshot without a display)

**When**: any change to a `gui/pages/*`, `gui/widgets/*`, or `gui/theme/*.qss` file — layout,
spacing, color, or widget lifecycle. Type-checking and pytest do not catch Qt layout bugs
(stretch-factor gaps, ghost widgets from deferred deletion, low-contrast QSS).

**How**:
1. Set `QT_QPA_PLATFORM=offscreen` before constructing `QApplication` (no real display
   needed — this runs headless in CI or over SSH).
2. Boot exactly like `main.py`: `configure_logging()` → `DatabaseManager()` →
   `seed_from_env_file()` → `PipelineHooks()` → `QApplication` → `MainWindow(db, app, hooks)`
   → `window.show()`. Booting through a shortcut that skips steps can mask bugs that only
   show up in the real startup order (e.g. `refresh()` firing twice — once in `__init__`,
   once from a nav-change signal fired only after `show()`).
3. Call `window.grab()` (or grab the specific widget) and save to PNG.
4. Read the PNG back and visually compare against the change's intent. Do this **before**
   claiming a layout/theme fix works — code review alone missed both the title-swallows-
   space bug and the duplicate stat-card bug in this repo.

## 2. AI cache invalidation when iterating on a prompt

**When**: after editing anything in `ati/ai/prompts.py`, before re-running a live search to
verify the new prompt's behavior.

**Why**: `AiCache` (`ati/ai/cache.py`) keys purely on input content-hash, not prompt
version. A prompt fix can be 100% correct in code and still appear to "not work" in a live
test because the cached response was computed under the old prompt.

**How**: clear the relevant cache rows before re-testing:
```sql
DELETE FROM ai_cache WHERE operation = '<operation_name>';
-- operation_name matches the AI_MAX_TOKENS keys in constants.py:
-- 'query_expansion' | 'summary' | 'decision_rank' | 'company_identification' | 'contact_identification'
```
If results look suspiciously identical across two runs after a prompt change, suspect stale
cache before suspecting the fix.

## 3. `.env` location check

**When**: user reports "the app isn't picking up my API key" after editing `.env`.

**Why**: the correct location is `ATI/.env` (this project directory). This has been
mis-saved to the parent `Anmac Export/.env` folder more than once, and the app silently
behaves as if unconfigured rather than erroring loudly.

**How**: `find .. -maxdepth 2 -name ".env" -newer <known-good-reference>` or compare
modification timestamps of `ATI/.env` vs. any `.env` one level up. If found in the wrong
place, `cp` it into `ATI/.env` and re-run `seed_from_env_file()` (or just relaunch — it
runs automatically at startup).

## 4. Secrets hygiene during testing

**When**: writing or running any script/test that touches `ati.config.secrets`.

**Why**: `keyring` on this Mac writes to the **real OS Keychain**. Temp-directory
redirection of `get_app_data_dir()` (e.g. for isolated test runs) only redirects the
Fernet-based *fallback* store — it does not redirect real `keyring` calls. A test using
placeholder values like `sk-test-123` can silently overwrite the user's real OpenAI/Tavily
key in the system keychain.

**How**:
- Never call `secrets.set_secret(...)` with fabricated values against the live app config.
- If you must exercise secrets-dependent code in a test, mock `ati.config.secrets.get_secret`
  / `set_secret` directly rather than letting real calls reach `keyring`.
- If contamination already happened, explicitly `secrets.delete_secret(name)` or overwrite
  with the real value — verify only by length/prefix, never print or log a full secret
  value.

## 5. Live end-to-end search verification

**When**: after a change to `search_pipeline.py`, any connector, or any AI extraction/
scoring step, before telling the user "this is fixed."

**How**:
1. Confirm real API keys are seeded (`.env` in the right place — see skill 3).
2. Clear relevant AI cache rows if prompts changed (skill 2).
3. Run a real search through the same `SearchPipeline.run()` path the GUI/bot use (via
   `build_pipeline()` — don't hand-construct a partial pipeline that skips steps).
4. Inspect actual persisted `Company`/`Contact` rows, not just log lines — log lines can
   look successful while `_score_persist_and_summarize()` silently skips persistence (e.g.
   the `is_plausible_buyer` filter).
5. Check `api_usage_log` / `BudgetGuard` state if results look too sparse or too cheap —
   distinguish "the fix didn't work" from "the daily budget cap silently stopped calls."

## 6. Regression tests from real garbage, not paraphrases

**When**: fixing any data-quality bug discovered via live testing (garbled emails,
mis-ranked titles, wrong company names, etc.).

**How**: copy the *literal* offending string observed in real output into the test file as
a fixture/assertion input (see `tests/test_extraction.py` for examples like
`aln@ura.de`-style fragments). A paraphrased or idealized version of the bug can pass even
when the real-world edge case would still fail — the exact string is the actual spec.

## 7. Testing async pipeline code without live network calls

**When**: adding tests for anything in `orchestration/`, `connectors/`, or `ai/`.

**How**: mock `openai`/Tavily clients with `unittest.mock.AsyncMock`/`MagicMock`; the test
suite (`asyncio_mode = "auto"` in `pyproject.toml`) needs no `@pytest.mark.asyncio`
decorator. If mocking an OpenAI client, set `client.model = "gpt-4o-mini"` explicitly (a
bare `MagicMock` there breaks SQLite parameter binding when the model name gets logged into
`ai_cache`). Use the `db` fixture from `tests/conftest.py` (real temp-file SQLite, not
`:memory:` — see CLAUDE.md) for anything touching persistence.

## 8. Cost-conscious feature design

**When**: adding any new AI-backed feature or extraction step.

**How, in priority order**:
1. Can a regex/heuristic handle the common case, with AI only as a fallback when the cheap
   path finds nothing? (Precedent: `_populate_contacts_with_ai_fallback`.)
2. Can the new signal piggyback onto an *existing* AI call's JSON response instead of
   adding a new round-trip? (Precedent: `is_plausible_buyer` added to the existing
   `summarize_company()` call.)
3. Only if neither applies, add a genuinely new AI call — and add its token budget to
   `AI_MAX_TOKENS` in `constants.py` and confirm it's gated by `BudgetGuard`.

This project's budget target is $0–30/month; every new AI call is a recurring cost, not a
one-time implementation cost.
