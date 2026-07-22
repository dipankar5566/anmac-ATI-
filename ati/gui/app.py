"""Main application window: sidebar navigation over a stacked set of pages, plus a
persistent budget-usage indicator. Owns the DatabaseManager-backed repositories that
every page shares.
"""

from __future__ import annotations

import logging

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QProgressBar,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ati.config.constants import APP_DISPLAY_NAME
from ati.config.settings import AppSettings
from ati.core.db import DatabaseManager
from ati.core.models import Company
from ati.core.repository import ApiUsageRepository, CompanyRepository, SearchRepository, SettingsRepository
from ati.gui.pages.dashboard_page import DashboardPage
from ati.gui.pages.history_page import HistoryPage
from ati.gui.pages.results_page import ResultsPage
from ati.gui.pages.search_page import SearchPage
from ati.gui.pages.settings_page import SettingsPage
from ati.gui.theme.theme_manager import apply_theme
from ati.orchestration.hooks import PipelineHooks

logger = logging.getLogger(__name__)

_PAGES = ["Dashboard", "Search", "Leads", "History", "Settings"]
_LEADS_PAGE_INDEX = _PAGES.index("Leads")
_DASHBOARD_PAGE_INDEX = _PAGES.index("Dashboard")


class MainWindow(QMainWindow):
    def __init__(self, db: DatabaseManager, app, hooks: PipelineHooks | None = None) -> None:
        super().__init__()
        self._db = db
        self._app = app
        self._hooks = hooks or PipelineHooks()

        self._settings_repo = SettingsRepository(db)
        self._company_repo = CompanyRepository(db)
        self._search_repo = SearchRepository(db)
        self._usage_repo = ApiUsageRepository(db)
        self._settings = AppSettings.load(self._settings_repo)

        self.setWindowTitle(APP_DISPLAY_NAME)
        self.resize(1280, 800)

        apply_theme(self._app, self._settings.theme)

        central = QWidget()
        outer_layout = QHBoxLayout(central)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        sidebar = self._build_sidebar()
        outer_layout.addWidget(sidebar)

        self._stack = QStackedWidget()
        outer_layout.addWidget(self._stack)

        self._dashboard_page = DashboardPage(
            self._company_repo, self._usage_repo, self._settings_repo, self._settings.theme
        )
        self._search_page = SearchPage(self._db, self._hooks, self._on_search_finished)
        self._results_page = ResultsPage(self._company_repo, self._hooks)
        self._history_page = HistoryPage(self._search_repo, self._company_repo, self._on_reopen_search)
        self._settings_page = SettingsPage(self._settings_repo, self._on_theme_changed)

        for page in (
            self._dashboard_page, self._search_page, self._results_page,
            self._history_page, self._settings_page,
        ):
            self._stack.addWidget(page)

        self.setCentralWidget(central)
        self._nav_list.setCurrentRow(_DASHBOARD_PAGE_INDEX)
        self._refresh_budget_display()

    @property
    def settings(self) -> AppSettings:
        """Current settings snapshot as of last load - used by main.py to build the
        extension AppContext. Extensions should re-load from SettingsRepository themselves
        if they need up-to-date values after startup, since this doesn't auto-refresh."""
        return self._settings

    def add_extension_page(self, label: str, widget_factory) -> None:
        """Real (not stubbed) sidebar-injection point for future extension modules - see
        ati/extensions/README.md. Adds a new sidebar entry and stacked page backed by the
        widget the extension's factory returns."""
        page = widget_factory()
        self._stack.addWidget(page)
        self._nav_list.addItem(label)

    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(220)
        layout = QVBoxLayout(sidebar)

        app_label = QLabel(APP_DISPLAY_NAME)
        app_label.setStyleSheet("font-size: 16px; font-weight: 700; padding: 16px 12px;")
        app_label.setWordWrap(True)
        layout.addWidget(app_label)

        self._nav_list = QListWidget()
        self._nav_list.addItems(_PAGES)
        self._nav_list.currentRowChanged.connect(self._on_nav_changed)
        layout.addWidget(self._nav_list)

        self._budget_label = QLabel()
        self._budget_label.setStyleSheet("padding: 12px; color: gray; font-size: 11px;")
        layout.addWidget(self._budget_label)
        self._budget_bar = QProgressBar()
        self._budget_bar.setTextVisible(False)
        self._budget_bar.setFixedHeight(6)
        layout.addWidget(self._budget_bar)
        layout.addStretch()

        return sidebar

    def _on_nav_changed(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        if index == _DASHBOARD_PAGE_INDEX:
            self._dashboard_page.refresh()
        self._refresh_budget_display()

    def _on_search_finished(self, search_id: int) -> None:
        companies = self._search_repo.list_result_companies(search_id, self._company_repo)
        self._results_page.show_companies(companies)
        self._dashboard_page.refresh()
        self._history_page.refresh()
        self._refresh_budget_display()
        self._nav_list.setCurrentRow(_LEADS_PAGE_INDEX)

    def _on_reopen_search(self, companies: list[Company]) -> None:
        self._results_page.show_companies(companies)
        self._nav_list.setCurrentRow(_LEADS_PAGE_INDEX)

    def _on_theme_changed(self, theme: str) -> None:
        apply_theme(self._app, theme)
        self._dashboard_page.set_theme(theme)
        self._settings = AppSettings.load(self._settings_repo)

    def _refresh_budget_display(self) -> None:
        spent = self._usage_repo.spend_today()
        budget = self._settings_repo.get("daily_budget_usd", self._settings.daily_budget_usd) or 1.0
        self._budget_label.setText(f"Today's spend\n${spent:.2f} / ${budget:.2f}")
        self._budget_bar.setValue(int(min(100, (spent / budget) * 100)))

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._db.close_thread_connection()
        super().closeEvent(event)
