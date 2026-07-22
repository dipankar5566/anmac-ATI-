"""Product dropdown: the 10 fixed products plus a 'Custom...' option revealing a free-text field."""

from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QLineEdit, QVBoxLayout, QWidget

from ati.config.constants import CUSTOM_PRODUCT_LABEL, FIXED_PRODUCTS


class ProductSelector(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._combo = QComboBox()
        self._combo.addItems([*FIXED_PRODUCTS, CUSTOM_PRODUCT_LABEL])
        self._custom_input = QLineEdit()
        self._custom_input.setPlaceholderText("Enter a custom product name...")
        self._custom_input.setVisible(False)

        self._combo.currentTextChanged.connect(self._on_change)

        layout.addWidget(self._combo)
        layout.addWidget(self._custom_input)

    def _on_change(self, text: str) -> None:
        self._custom_input.setVisible(text == CUSTOM_PRODUCT_LABEL)

    def selected_product(self) -> tuple[str | None, str | None]:
        """Returns (product, custom_product) - at most one is non-None."""
        current = self._combo.currentText()
        if current == CUSTOM_PRODUCT_LABEL:
            return None, self._custom_input.text().strip() or None
        return current, None
