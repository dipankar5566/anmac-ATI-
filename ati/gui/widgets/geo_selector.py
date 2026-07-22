"""Country -> State/Region combo -> City free-text -> Worldwide checkbox (disables the rest)."""

from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QVBoxLayout, QWidget

from ati.config.constants import WORLDWIDE_LABEL
from ati.utils.geo_data import list_country_names, list_states

_SELECT_COUNTRY_PLACEHOLDER = "Select a country..."
_ANY_STATE_PLACEHOLDER = "Any state/province"


class GeoSelector(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._country_combo = QComboBox()
        self._country_combo.addItem(_SELECT_COUNTRY_PLACEHOLDER)
        self._country_combo.addItems(list_country_names())

        self._state_combo = QComboBox()
        self._state_combo.addItem(_ANY_STATE_PLACEHOLDER)

        self._city_input = QLineEdit()
        self._city_input.setPlaceholderText("City (optional)")

        self._worldwide_checkbox = QCheckBox(WORLDWIDE_LABEL)

        self._country_combo.currentTextChanged.connect(self._on_country_change)
        self._worldwide_checkbox.toggled.connect(self._on_worldwide_toggle)

        layout.addWidget(self._country_combo)
        layout.addWidget(self._state_combo)
        layout.addWidget(self._city_input)
        layout.addWidget(self._worldwide_checkbox)

    def _on_country_change(self, country: str) -> None:
        self._state_combo.clear()
        self._state_combo.addItem(_ANY_STATE_PLACEHOLDER)
        states = list_states(country)
        if states:
            self._state_combo.addItems(states)

    def _on_worldwide_toggle(self, checked: bool) -> None:
        self._country_combo.setEnabled(not checked)
        self._state_combo.setEnabled(not checked)
        self._city_input.setEnabled(not checked)

    def selection(self) -> tuple[str | None, str | None, str | None, bool]:
        """Returns (country, state_region, city, worldwide)."""
        if self._worldwide_checkbox.isChecked():
            return None, None, None, True
        country = self._country_combo.currentText()
        if country == _SELECT_COUNTRY_PLACEHOLDER:
            country = None
        state = self._state_combo.currentText()
        if state == _ANY_STATE_PLACEHOLDER:
            state = None
        city = self._city_input.text().strip() or None
        return country, state, city, False
