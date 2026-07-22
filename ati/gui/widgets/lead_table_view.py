"""QTableView configured for the lead table. Filtering is handled by re-querying the
repository from the Results page (see CompanyRepository.list_leads) rather than an
in-memory Qt proxy model, since the data already comes from a SQL query - re-running that
query with different filter parameters is simpler than duplicating filter logic client-side.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView

from ati.gui.widgets.lead_table_model import LeadTableModel

# Default width (px) for every column except "Company" (index 0), which stretches to fill
# whatever's left. Without explicit defaults, Qt gives every column the same ~100px
# regardless of content - too narrow for "Country"/"Decision Maker" and too wide for
# "Score"/"Source", and column 0's stretch share shrinks to near-nothing once the other
# six columns claim their default width.
_DEFAULT_COLUMN_WIDTHS: dict[int, int] = {
    1: 150,  # Country - long names like "United Arab Emirates" need the room
    2: 55,   # Score - always a bare 0-100 number
    3: 150,  # Decision Maker - hover tooltip covers the rare longer name/title combo
    4: 100,  # Verified Email - header text itself needs this even though "Yes"/"No" doesn't
    5: 60,   # Source - always a short connector name
    6: 100,  # Last Updated - same: header text is the binding constraint, not the date value
}


class LeadTableView(QTableView):
    company_selected = Signal(object)  # emits a Company

    def __init__(self, model: LeadTableModel, parent=None) -> None:
        super().__init__(parent)
        self._model = model
        self.setModel(model)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)

        header = self.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        # Floor only protects the stretch column (0) from vanishing if the window is
        # narrowed a lot - well below the deliberately-tight widths set below, so it
        # doesn't fight them.
        header.setMinimumSectionSize(40)
        for column, width in _DEFAULT_COLUMN_WIDTHS.items():
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.setColumnWidth(column, width)

        self.verticalHeader().setVisible(False)
        self.doubleClicked.connect(self._on_double_clicked)
        self.clicked.connect(self._on_double_clicked)

    def _on_double_clicked(self, index) -> None:
        company = self._model.company_at(index.row())
        if company is not None:
            self.company_selected.emit(company)

    def selected_company(self):
        index = self.currentIndex()
        return self._model.company_at(index.row()) if index.isValid() else None
