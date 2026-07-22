"""Settings page: API keys, budget/rate limits, connectors, appearance, and Telegram -
everything AppSettings and ati.config.secrets expose, editable from one place.

"Test Connection" buttons make one lightweight, free verification call synchronously
(a model-list call for OpenAI, getMe for Telegram) - a brief GUI pause for a manual,
infrequent settings action is an acceptable trade-off against adding QThread plumbing
just for this.
"""

from __future__ import annotations

from collections.abc import Callable

import requests
from openai import OpenAI
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ati.config import secrets as secrets_module
from ati.config.constants import (
    APP_DISPLAY_NAME,
    OPENAI_MODEL_PRICES,
    THEME_DARK,
    THEME_LIGHT,
)
from ati.config.secrets import get_app_data_dir
from ati.config.settings import AppSettings
from ati.core.repository import SettingsRepository

_THEME_LABELS = {THEME_LIGHT: "Light", THEME_DARK: "Dark"}


def _key_row(layout: QFormLayout, label: str) -> tuple[QLineEdit, QPushButton]:
    field = QLineEdit()
    field.setEchoMode(QLineEdit.EchoMode.Password)
    row = QHBoxLayout()
    row.addWidget(field)
    show_button = QPushButton("Show")
    show_button.setObjectName("SecondaryButton")
    show_button.setCheckable(True)
    show_button.toggled.connect(
        lambda checked: field.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
    )
    row.addWidget(show_button)
    container = QWidget()
    container.setLayout(row)
    layout.addRow(label, container)
    return field, show_button


class SettingsPage(QWidget):
    def __init__(self, settings_repo: SettingsRepository, on_theme_changed: Callable[[str], None], parent=None) -> None:
        super().__init__(parent)
        self._settings_repo = settings_repo
        self._on_theme_changed = on_theme_changed
        self._settings = AppSettings.load(settings_repo)

        outer = QVBoxLayout(self)
        title = QLabel("Settings")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        outer.addWidget(title)

        tabs = QTabWidget()
        tabs.addTab(self._build_api_keys_tab(), "API Keys")
        tabs.addTab(self._build_budget_tab(), "Budget && Rate Limits")
        tabs.addTab(self._build_connectors_tab(), "Connectors")
        tabs.addTab(self._build_appearance_tab(), "Appearance")
        tabs.addTab(self._build_telegram_tab(), "Telegram")
        tabs.addTab(self._build_about_tab(), "About")
        outer.addWidget(tabs)

        save_row = QHBoxLayout()
        save_button = QPushButton("Save Settings")
        save_button.clicked.connect(self._save)
        save_row.addWidget(save_button)
        save_row.addStretch()
        outer.addLayout(save_row)

    # --- API Keys ---------------------------------------------------------------

    def _build_api_keys_tab(self) -> QWidget:
        widget = QWidget()
        layout = QFormLayout(widget)

        self._openai_key, _ = _key_row(layout, "OpenAI API Key")
        self._openai_key.setText(secrets_module.get_secret("openai_api_key") or "")
        test_openai = QPushButton("Test Connection")
        test_openai.setObjectName("SecondaryButton")
        test_openai.clicked.connect(self._test_openai)
        layout.addRow("", test_openai)

        self._tavily_key, _ = _key_row(layout, "Tavily API Key")
        self._tavily_key.setText(secrets_module.get_secret("tavily_api_key") or "")

        self._places_key, _ = _key_row(layout, "Google Places API Key (optional)")
        self._places_key.setText(secrets_module.get_secret("google_places_api_key") or "")

        if secrets_module.using_fallback():
            warning = QLabel(
                "No OS credential store was found - keys are stored in an encrypted local "
                "file instead of your system's secure credential locker."
            )
            warning.setWordWrap(True)
            warning.setStyleSheet("color: #d33b3b;")
            layout.addRow(warning)

        return widget

    def _test_openai(self) -> None:
        key = self._openai_key.text().strip()
        if not key:
            QMessageBox.warning(self, "Missing key", "Enter an OpenAI API key first.")
            return
        try:
            OpenAI(api_key=key).models.list()
        except Exception as exc:
            QMessageBox.critical(self, "Connection failed", f"Could not verify the OpenAI key:\n{exc}")
            return
        QMessageBox.information(self, "Success", "OpenAI API key looks valid.")

    # --- Budget & Rate Limits -----------------------------------------------------

    def _build_budget_tab(self) -> QWidget:
        widget = QWidget()
        layout = QFormLayout(widget)

        self._daily_budget_spin = QDoubleSpinBox()
        self._daily_budget_spin.setRange(0.1, 100.0)
        self._daily_budget_spin.setPrefix("$ ")
        self._daily_budget_spin.setValue(self._settings.daily_budget_usd)
        layout.addRow("Daily spend cap (all connectors + AI combined)", self._daily_budget_spin)

        self._max_results_spin = QSpinBox()
        self._max_results_spin.setRange(5, 200)
        self._max_results_spin.setValue(self._settings.max_results_per_search)
        layout.addRow("Default max results per search", self._max_results_spin)

        self._ai_model_combo = QComboBox()
        self._ai_model_combo.addItems(list(OPENAI_MODEL_PRICES.keys()))
        if self._settings.ai_model in OPENAI_MODEL_PRICES:
            self._ai_model_combo.setCurrentText(self._settings.ai_model)
        layout.addRow("OpenAI model", self._ai_model_combo)

        return widget

    # --- Connectors -----------------------------------------------------------------

    def _build_connectors_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)

        self._places_enabled_check = QCheckBox(
            "Enable Google Places (off by default - costs more per call than Tavily)"
        )
        self._places_enabled_check.setChecked(self._settings.google_places_enabled)
        layout.addWidget(self._places_enabled_check)

        self._ai_decision_rank_check = QCheckBox(
            "Use AI to tie-break ambiguous/non-English job titles (off by default - extra AI cost)"
        )
        self._ai_decision_rank_check.setChecked(self._settings.ai_decision_rank_enabled)
        layout.addWidget(self._ai_decision_rank_check)

        layout.addStretch()
        return widget

    # --- Appearance -----------------------------------------------------------------

    def _build_appearance_tab(self) -> QWidget:
        widget = QWidget()
        layout = QFormLayout(widget)

        self._theme_combo = QComboBox()
        for value, label in _THEME_LABELS.items():
            self._theme_combo.addItem(label, value)
        current_index = self._theme_combo.findData(self._settings.theme)
        if current_index >= 0:
            self._theme_combo.setCurrentIndex(current_index)
        layout.addRow("Theme", self._theme_combo)

        return widget

    # --- Telegram -----------------------------------------------------------------

    def _build_telegram_tab(self) -> QWidget:
        widget = QWidget()
        layout = QFormLayout(widget)

        self._telegram_enabled_check = QCheckBox("Enable Telegram companion bot")
        self._telegram_enabled_check.setChecked(self._settings.telegram_enabled)
        layout.addRow(self._telegram_enabled_check)

        self._telegram_token_field, _ = _key_row(layout, "Bot Token (from @BotFather)")
        self._telegram_token_field.setText(secrets_module.get_secret("telegram_bot_token") or "")

        self._telegram_user_id_field = QLineEdit()
        if self._settings.telegram_authorized_user_id is not None:
            self._telegram_user_id_field.setText(str(self._settings.telegram_authorized_user_id))
        self._telegram_user_id_field.setPlaceholderText("Your numeric Telegram user ID (from @userinfobot)")
        layout.addRow("Authorized User ID", self._telegram_user_id_field)

        self._telegram_threshold_spin = QDoubleSpinBox()
        self._telegram_threshold_spin.setRange(0, 100)
        self._telegram_threshold_spin.setValue(self._settings.telegram_alert_score_threshold)
        layout.addRow("Alert score threshold", self._telegram_threshold_spin)

        test_button = QPushButton("Send Test Message")
        test_button.setObjectName("SecondaryButton")
        test_button.clicked.connect(self._test_telegram)
        layout.addRow("", test_button)

        note = QLabel(
            "The bot only runs while this desktop app is open, and only responds to the "
            "Telegram user ID above - anyone else who messages it is ignored."
        )
        note.setWordWrap(True)
        layout.addRow(note)

        return widget

    def _test_telegram(self) -> None:
        token = self._telegram_token_field.text().strip()
        chat_id = self._telegram_user_id_field.text().strip()
        if not token or not chat_id:
            QMessageBox.warning(self, "Missing info", "Enter both a bot token and your Telegram user ID first.")
            return
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": f"{APP_DISPLAY_NAME}: test message from Settings."},
                timeout=10,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            QMessageBox.critical(self, "Test failed", f"Could not send a test message:\n{exc}")
            return
        if not payload.get("ok"):
            QMessageBox.critical(self, "Test failed", str(payload.get("description", payload)))
            return
        QMessageBox.information(self, "Success", "Test message sent - check Telegram.")

    # --- About -----------------------------------------------------------------

    def _build_about_tab(self) -> QWidget:
        from ati import __version__

        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.addWidget(QLabel(f"<h3>{APP_DISPLAY_NAME}</h3>"))
        layout.addWidget(QLabel(f"Version {__version__}"))
        layout.addWidget(QLabel(f"Log files: {get_app_data_dir() / 'logs' / 'ati.log'}"))
        layout.addWidget(QLabel(f"Database: {get_app_data_dir() / 'ati.db'}"))
        layout.addWidget(QLabel("Internal tool for Anmac Exports - not for resale or redistribution."))
        layout.addStretch()
        return widget

    # --- Save -----------------------------------------------------------------

    def _save(self) -> None:
        secrets_module.set_secret("openai_api_key", self._openai_key.text().strip())
        secrets_module.set_secret("tavily_api_key", self._tavily_key.text().strip())
        secrets_module.set_secret("google_places_api_key", self._places_key.text().strip())
        secrets_module.set_secret("telegram_bot_token", self._telegram_token_field.text().strip())

        telegram_user_id = None
        raw_id = self._telegram_user_id_field.text().strip()
        if raw_id:
            try:
                telegram_user_id = int(raw_id)
            except ValueError:
                QMessageBox.warning(self, "Invalid Telegram ID", "Telegram User ID must be a number.")
                return

        new_theme = self._theme_combo.currentData()

        self._settings = AppSettings(
            theme=new_theme,
            enabled_connectors=["tavily"],
            google_places_enabled=self._places_enabled_check.isChecked(),
            daily_budget_usd=self._daily_budget_spin.value(),
            max_results_per_search=self._max_results_spin.value(),
            ai_model=self._ai_model_combo.currentText(),
            ai_decision_rank_enabled=self._ai_decision_rank_check.isChecked(),
            dedup_fuzzy_threshold=self._settings.dedup_fuzzy_threshold,
            telegram_enabled=self._telegram_enabled_check.isChecked(),
            telegram_authorized_user_id=telegram_user_id,
            telegram_alert_score_threshold=self._telegram_threshold_spin.value(),
        )
        self._settings.save(self._settings_repo)
        self._on_theme_changed(new_theme)
        QMessageBox.information(self, "Saved", "Settings saved. Some changes (like enabling Telegram) take effect on next launch.")
