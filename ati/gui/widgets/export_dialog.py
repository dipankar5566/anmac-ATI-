"""Export dialog: user-selectable column checklist, format choice, and destination path."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ati.export.columns import DEFAULT_COLUMNS, EXPORT_COLUMNS


class ExportDialog(QDialog):
    def __init__(self, default_filename: str = "ati_leads", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export Leads")
        self.resize(420, 480)

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel("Columns to include:"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        column_container = QWidget()
        column_layout = QVBoxLayout(column_container)
        self._checkboxes: dict[str, QCheckBox] = {}
        for key, (label, _getter) in EXPORT_COLUMNS.items():
            checkbox = QCheckBox(label)
            checkbox.setChecked(key in DEFAULT_COLUMNS)
            self._checkboxes[key] = checkbox
            column_layout.addWidget(checkbox)
        column_layout.addStretch()
        scroll.setWidget(column_container)
        layout.addWidget(scroll)

        layout.addWidget(QLabel("Format:"))
        format_row = QHBoxLayout()
        self._excel_radio = QRadioButton("Excel (.xlsx)")
        self._excel_radio.setChecked(True)
        self._csv_radio = QRadioButton("CSV")
        self._json_radio = QRadioButton("JSON")
        format_row.addWidget(self._excel_radio)
        format_row.addWidget(self._csv_radio)
        format_row.addWidget(self._json_radio)
        layout.addLayout(format_row)

        path_row = QHBoxLayout()
        self._path_input = QLineEdit(str(Path.home() / "Downloads" / f"{default_filename}.xlsx"))
        browse_button = QPushButton("Browse...")
        browse_button.setObjectName("SecondaryButton")
        browse_button.clicked.connect(self._browse)
        path_row.addWidget(self._path_input)
        path_row.addWidget(browse_button)
        layout.addLayout(path_row)

        self._excel_radio.toggled.connect(self._sync_extension)
        self._csv_radio.toggled.connect(self._sync_extension)
        self._json_radio.toggled.connect(self._sync_extension)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _sync_extension(self) -> None:
        path = Path(self._path_input.text())
        self._path_input.setText(str(path.with_suffix(f".{self.selected_format()}")))

    def _browse(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Leads", self._path_input.text())
        if path:
            self._path_input.setText(path)

    def selected_format(self) -> str:
        if self._csv_radio.isChecked():
            return "csv"
        if self._json_radio.isChecked():
            return "json"
        return "xlsx"

    def selected_columns(self) -> list[str]:
        selected = [key for key, box in self._checkboxes.items() if box.isChecked()]
        return selected or list(DEFAULT_COLUMNS)

    def destination_path(self) -> Path:
        return Path(self._path_input.text())
