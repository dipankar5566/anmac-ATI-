"""Command/conversation handlers: /search (guided conversation), /status, /leads, /help.

All handlers drive the exact same ati.orchestration.search_pipeline.SearchPipeline the
desktop GUI uses, so a Telegram-triggered search behaves identically to a GUI one - same
scoring, same dedup, same shared daily budget guard. High-score alerts are NOT sent
directly from here; they flow automatically through the PipelineHooks HOOK_POST_SUMMARY
hook registered by TelegramBotService, which fires for every search regardless of which
front-end triggered it (see ati.telegram_bot.bot).
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from telegram import ReplyKeyboardMarkup, ReplyKeyboardRemove, Update
from telegram.ext import ContextTypes, ConversationHandler

from ati.config.constants import CUSTOM_PRODUCT_LABEL, FIXED_PRODUCTS, WORLDWIDE_LABEL
from ati.config.settings import AppSettings
from ati.core.db import DatabaseManager
from ati.core.models import SearchQueryInput
from ati.core.repository import CompanyRepository, SearchRepository, SettingsRepository
from ati.export.excel_exporter import export_to_excel
from ati.orchestration.factory import build_pipeline
from ati.orchestration.hooks import PipelineHooks
from ati.orchestration.search_pipeline import SearchPipeline

logger = logging.getLogger(__name__)

PRODUCT, GEOGRAPHY, CONFIRM = range(3)


class TelegramHandlers:
    def __init__(self, db: DatabaseManager, hooks: PipelineHooks) -> None:
        self._db = db
        self._hooks = hooks

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(
            "Anmac Trade Intelligence bot\n\n"
            "/search - run a new buyer search\n"
            "/status - check the last search's status\n"
            "/leads - get the top leads from the last search as an Excel file\n"
            "/cancel - cancel the current /search conversation"
        )

    async def cmd_search_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data.clear()
        keyboard = [[p] for p in FIXED_PRODUCTS] + [[CUSTOM_PRODUCT_LABEL]]
        await update.message.reply_text(
            "Which product?",
            reply_markup=ReplyKeyboardMarkup(keyboard, one_time_keyboard=True, resize_keyboard=True),
        )
        return PRODUCT

    async def cmd_search_product(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        text = update.message.text.strip()
        if text == CUSTOM_PRODUCT_LABEL:
            context.user_data["awaiting_custom_product"] = True
            await update.message.reply_text("Type the custom product name:", reply_markup=ReplyKeyboardRemove())
            return PRODUCT
        if context.user_data.pop("awaiting_custom_product", False):
            context.user_data["custom_product"] = text
            context.user_data["product"] = None
        else:
            context.user_data["product"] = text
            context.user_data["custom_product"] = None
        await update.message.reply_text(
            f"Target country? (or type '{WORLDWIDE_LABEL}')", reply_markup=ReplyKeyboardRemove()
        )
        return GEOGRAPHY

    async def cmd_search_geography(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        text = update.message.text.strip()
        worldwide = text.lower() == WORLDWIDE_LABEL.lower()
        context.user_data["country"] = None if worldwide else text
        context.user_data["worldwide"] = worldwide

        query_input = self._build_query_input(context)
        pipeline = self._build_pipeline()
        estimate = await pipeline.estimate_cost(query_input)
        context.user_data["_pipeline"] = pipeline
        context.user_data["_query_input"] = query_input

        await update.message.reply_text(
            f"Estimated cost: ${estimate['total_estimated_usd']:.2f} "
            f"(${estimate['remaining_budget_today']:.2f} left in today's budget).\n"
            "Reply 'yes' to run this search, or anything else to cancel."
        )
        return CONFIRM

    async def cmd_search_confirm(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if update.message.text.strip().lower() not in ("yes", "y"):
            context.user_data.clear()
            await update.message.reply_text("Cancelled.")
            return ConversationHandler.END

        pipeline: SearchPipeline = context.user_data["_pipeline"]
        query_input: SearchQueryInput = context.user_data["_query_input"]
        await update.message.reply_text("Running search - this can take a minute or two...")

        search_id = await pipeline.run(query_input, lambda event: None)

        search_repo = SearchRepository(self._db)
        company_repo = CompanyRepository(self._db)
        record = search_repo.get(search_id)
        companies = search_repo.list_result_companies(search_id, company_repo)
        top = sorted(companies, key=lambda c: c.lead_score, reverse=True)[:10]

        result_count = record.result_count if record else len(companies)
        status = record.status if record else "completed"
        lines = [f"Search #{search_id} {status} - {result_count} leads found. Top results:"]
        for company in top:
            best = company.best_contact
            contact = f" | {best.name or best.email or ''}" if best else ""
            lines.append(f"- {company.name} ({company.lead_score:.0f}/100){contact}")
        await update.message.reply_text("\n".join(lines) if companies else "No leads found for this search.")

        context.user_data.clear()
        return ConversationHandler.END

    async def cmd_search_cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data.clear()
        await update.message.reply_text("Search cancelled.", reply_markup=ReplyKeyboardRemove())
        return ConversationHandler.END

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        recent = SearchRepository(self._db).list_recent(limit=1)
        if not recent:
            await update.message.reply_text("No searches have been run yet.")
            return
        s = recent[0]
        geo = "Worldwide" if s.worldwide else (s.country or "any location")
        await update.message.reply_text(
            f"Search #{s.id}: {s.status} - {s.result_count} leads "
            f"({s.product or s.custom_product or 'custom product'}, {geo})"
        )

    async def cmd_leads(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        search_repo = SearchRepository(self._db)
        company_repo = CompanyRepository(self._db)
        recent = search_repo.list_recent(limit=1)
        if not recent:
            await update.message.reply_text("No searches have been run yet.")
            return

        companies = search_repo.list_result_companies(recent[0].id, company_repo)
        if not companies:
            await update.message.reply_text("The last search found no leads.")
            return

        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / f"ati_leads_search_{recent[0].id}.xlsx"
            export_to_excel(companies, path, hooks=self._hooks)
            with path.open("rb") as f:
                await update.message.reply_document(document=f, filename=path.name)

    def _build_query_input(self, context: ContextTypes.DEFAULT_TYPE) -> SearchQueryInput:
        settings = AppSettings.load(SettingsRepository(self._db))
        return SearchQueryInput(
            product=context.user_data.get("product"),
            custom_product=context.user_data.get("custom_product"),
            country=context.user_data.get("country"),
            worldwide=context.user_data.get("worldwide", False),
            max_results=settings.max_results_per_search,
            created_by="telegram",
        )

    def _build_pipeline(self) -> SearchPipeline:
        return build_pipeline(self._db, self._hooks)
