"""Table model backing the Results page's lead table."""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from ati.core.models import Company

COLUMNS: list[tuple[str, str]] = [
    ("name", "Company"),
    ("country", "Country"),
    ("lead_score", "Score"),
    ("best_contact", "Decision Maker"),
    ("verified", "Verified Email"),
    ("source", "Source"),
    ("last_updated_at", "Last Updated"),
]


class LeadTableModel(QAbstractTableModel):
    def __init__(self, companies: list[Company] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._companies: list[Company] = companies or []

    def set_companies(self, companies: list[Company]) -> None:
        self.beginResetModel()
        self._companies = companies
        self.endResetModel()

    def add_companies(self, companies: list[Company]) -> None:
        if not companies:
            return
        start = len(self._companies)
        self.beginInsertRows(QModelIndex(), start, start + len(companies) - 1)
        self._companies.extend(companies)
        self.endInsertRows()

    def companies(self) -> list[Company]:
        return list(self._companies)

    def company_at(self, row: int) -> Company | None:
        if 0 <= row < len(self._companies):
            return self._companies[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802 (Qt override)
        return 0 if parent.isValid() else len(self._companies)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return COLUMNS[section][1]
        return None

    @staticmethod
    def _cell_text(company: Company, key: str) -> str:
        if key == "name":
            return company.name
        if key == "country":
            return company.country or ""
        if key == "lead_score":
            return f"{company.lead_score:.0f}"
        if key == "best_contact":
            best = company.best_contact
            if best is None:
                return ""
            return f"{best.name or 'Unnamed'} ({best.title})" if best.title else (best.name or "")
        if key == "verified":
            return "Yes" if any(c.email_verification_status == "valid" for c in company.contacts) else "No"
        if key == "source":
            return company.sources[0].connector_name if company.sources else ""
        if key == "last_updated_at":
            return company.last_updated_at[:10] if company.last_updated_at else ""
        return ""

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if not index.isValid():
            return None
        company = self._companies[index.row()]
        key = COLUMNS[index.column()][0]

        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            # Same role handles both: cells commonly truncate visually (long company/
            # country/decision-maker names), and a hover tooltip with the full text is
            # the standard way to keep that content reachable without narrowing other
            # columns to make room for the rare very-long value.
            return self._cell_text(company, key)
        if role == Qt.ItemDataRole.TextAlignmentRole and key == "lead_score":
            return Qt.AlignmentFlag.AlignCenter
        return None
