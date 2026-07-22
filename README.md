# Anmac Trade Intelligence (ATI)

An internal AI-powered export lead discovery tool for **Anmac Exports**. ATI searches the
public web for potential international buyers of Anmac's products, scores each one as a
lead, summarizes why they might buy from India, and lets you export the results to
Excel/CSV/JSON - from a desktop app on your PC or remotely via a Telegram bot.

This tool belongs only to Anmac Exports. It is not for resale or redistribution.

## What it does

- Search by product (10 fixed products, or type your own) and geography (country, state,
  city, or Worldwide).
- AI query expansion: a search like "Organic Millet Importer Sweden" automatically fans out
  into organic food companies, retailers, wholesalers, distributors, and health food stores
  - you don't have to list each category yourself.
- Finds companies, publicly-published contact emails/phones, and named decision-makers
  (Procurement Manager, Buyer, Sourcing Manager, CEO, etc.), ranked by purchasing likelihood.
- Verifies emails by syntax + MX record only. **Never sends any email, and never guesses or
  purchases contact data** - only information a company has already published publicly is
  collected.
- Scores every lead 0-100 across 11 factors (buying signals, industry match, decision-maker
  availability, verified contact, geography, and more), with the full breakdown visible so
  the score is never a black box.
- Writes an AI summary per company: what they import, why they might buy from India, risk
  level, opportunity level.
- Deduplicates companies found across multiple sources/pages automatically.
- Exports to Excel, CSV, or JSON with columns you choose.
- Keeps a full search history with notes, reopenable at any time.
- A Telegram companion bot lets you trigger a search and get results from your phone, and
  sends you a proactive alert whenever any search (from the PC or Telegram) finds a
  high-scoring lead.
- Dashboard with charts (score distribution, top countries, source breakdown) and a running
  total of today's API spend against your daily budget cap.

## What it deliberately does NOT do (and why)

- **No LinkedIn scraping.** It violates LinkedIn's Terms of Service and creates real legal
  risk for Anmac. Only publicly indexed LinkedIn company info that shows up in general web
  search results is ever used.
- **No customs databases or government tender portals.** These need a dedicated integration
  per country/agency - a real future project, not something this phase attempts partially.
  See `ati/extensions/README.md` for how one would be added later.
- **No guessed or purchased emails.** Only emails a company has already published on its own
  site or a public directory are collected. No Hunter.io/Apollo/ZoomInfo-style enrichment.
- **Never sends email or SMTP-verifies mailboxes.** Verification is syntax + MX record only.

## A note on privacy/compliance

Some target markets are in the EU. ATI only collects business contact information that
companies have already published publicly (a legitimate-interest basis for B2B outreach),
and every piece of contact data keeps a record of exactly which public URL it came from (see
the "Sources" section of a lead's detail panel), so you can always show where it was found.
The Leads page has a **Delete Selected** button to fully remove a company and its contacts
on request. This is not exhaustive legal advice - if in doubt about a specific market's
rules, check with someone qualified before relying on this tool's output there.

---

## Installation (Windows)

### Step 1: Install Python

Download and install Python 3.11 or later from
[python.org/downloads](https://www.python.org/downloads/). During installation, **check the
box that says "Add python.exe to PATH"**.

### Step 2: Get the project files

Copy the whole `ATI` folder (the one containing `main.py`) onto your Windows PC.

### Step 3: Set up and run

Open Command Prompt, navigate to the `ATI` folder, then run:

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

The app window should open. A single `ATI.exe` you can double-click without any of the
above is a documented follow-up step once a Windows machine is available for the build -
see `packaging/build_instructions.md`.

### Step 4: Get your API keys

ATI needs two API keys to actually search and analyze anything (a third, for Google Places,
is optional and off by default). Both have a free tier and take a few minutes to set up:

**OpenAI API key** (powers the AI query expansion, summaries, and decision-maker ranking):
1. Go to [platform.openai.com](https://platform.openai.com) and create an account.
2. Go to **API Keys** in the left sidebar, click **Create new secret key**, copy it.
3. Add a small amount of billing credit (a few dollars covers a lot of searches - the app's
   default daily spend cap keeps this predictable).

**Tavily API key** (powers company/lead discovery search):
1. Go to [tavily.com](https://tavily.com) and sign up - the free tier includes 1,000
   search credits/month, which covers substantial use before you'd need to pay anything.
2. Copy your API key from the Tavily dashboard.

You can paste these keys in either of two places - both end up in the same secure storage:

**Option A - in the running app (recommended if the app is already open):**
Go to **Settings -> API Keys**, paste both keys in, click **Test Connection** next to
OpenAI to confirm it works, then **Save Settings** at the bottom.

**Option B - in a text file, before you ever launch the app:**
Copy `.env.example` (in the project folder, next to `main.py`) to a new file named exactly
`.env`, open it in your editor, and paste your keys after the `=` signs:
```
OPENAI_API_KEY=sk-...your key...
TAVILY_API_KEY=tvly-...your key...
```
The next time you run `python main.py`, ATI reads `.env` once and moves those values into
the same secure storage the Settings screen uses - it doesn't keep reading from the file
afterward, so you can leave it or delete it. `.env` is excluded from version control, so a
real key pasted there is never accidentally shared.

### Step 5 (optional): Set up the Telegram bot

1. Open Telegram, search for **@BotFather**, send `/newbot`, and follow the prompts to
   create a bot. BotFather gives you a token - copy it.
2. Search for **@userinfobot** in Telegram, message it, and it replies with your numeric
   user ID - copy that too.
3. Either paste the token and ID into **Settings -> Telegram** in the app (check **Enable
   Telegram companion bot**, click **Send Test Message**, then **Save Settings**), or add
   them to your `.env` file as `TELEGRAM_BOT_TOKEN`, `TELEGRAM_AUTHORIZED_USER_ID`, and
   `TELEGRAM_ENABLED=true`.
4. Restart ATI (Telegram enable/disable takes effect on next launch). Message your bot
   `/search` from your phone to try it.

The bot only ever responds to your Telegram user ID - anyone else who finds and messages it
is silently ignored. It only runs while the ATI desktop app is open on your PC.

---

## Using ATI

- **Dashboard**: overview stats and charts across every lead found so far.
- **Search**: pick a product and geography, optionally add extra context for the AI, set a
  max-results cap, then **Run Search**. Before it starts, you'll see an estimated cost and
  can confirm or cancel. Progress streams live in the log below the button.
- **Leads**: every lead found, filterable by text/score/country/verified-email. Click a row
  to see the full detail panel (AI summary, contacts, score breakdown, source URLs).
  **Export** opens a dialog to pick columns and a format (Excel/CSV/JSON). **Delete
  Selected** permanently removes a lead and its contacts.
- **History**: every past search (from the PC or Telegram), with notes and a **Reopen in
  Results** button to bring an old search's leads back into the Leads page.
- **Settings**: API keys, daily budget cap, default max results, which connectors are
  enabled, light/dark theme, and Telegram configuration.

### Budget safety

Every search shows an estimated cost before running, and a shared daily spend cap (default
$1.00/day, adjustable in Settings) applies across both the AI calls and the search
connector, whichever front-end (PC or Telegram) triggers them. The sidebar always shows
today's spend. Search results and AI outputs are cached, so re-running a similar search
rarely re-spends the full cost.

---

## Project structure (for future maintenance)

```
ATI/
├── main.py                 # entry point
├── ati/
│   ├── config/              # constants, user settings, secure API key storage
│   ├── core/                 # data models, database, scoring, dedup, extraction, email verification
│   ├── connectors/            # Tavily (primary), optional Google Places, pluggable for future sources
│   ├── ai/                     # OpenAI client, query expansion, summaries, decision-maker ranking
│   ├── orchestration/           # the search pipeline (pure asyncio, front-end agnostic) + Qt bridge
│   ├── export/                   # Excel/CSV/JSON exporters
│   ├── gui/                       # PySide6 desktop app
│   ├── telegram_bot/               # Telegram companion bot
│   └── extensions/                  # extension-point architecture for future modules (see its README.md)
├── data/                    # SQL schema + country/state reference data
├── tests/                   # pytest unit tests
└── packaging/                # PyInstaller spec + Windows build instructions
```

Every scoring factor, extraction rule, and prompt lives in its own small module with a
docstring explaining *why* it works the way it does - start there before changing behavior.

## Running the tests

```
pip install -r requirements-dev.txt
pytest
```

## Future expansion

The architecture is deliberately built so future modules (CRM, quotation generator,
document generator, tariff/compliance lookup, shipment tracking, WhatsApp integration,
calendar/follow-ups, an AI negotiation assistant, a voice assistant, a website chatbot, and
government/customs data connectors) can be added without rewriting anything here - see
`ati/extensions/README.md` for exactly how each one would plug in via the extension-point
system (`ati/extensions/base.py`) and the pipeline hooks in `ati/orchestration/hooks.py`.

## Support

This is an internal tool built for Anmac Exports. Logs are written to
`%APPDATA%\ATI\logs\ati.log` on Windows - check there first if something isn't working, and
include the relevant lines if you're troubleshooting an issue.
