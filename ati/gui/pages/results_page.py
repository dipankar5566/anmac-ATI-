"""Results page: filterable lead table, a detail panel (AI summary, contacts, score
breakdown, sources), export, and a "Delete lead" action so a company (and its contacts)
can be fully removed on request - see the README's compliance note on why this exists.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ati.core.models import Company
from ati.core.repository import CompanyRepository
from ati.export.csv_exporter import export_to_csv
from ati.export.excel_exporter import export_to_excel
from ati.export.json_exporter import export_to_json
from ati.gui.widgets.export_dialog import ExportDialog
from ati.gui.widgets.lead_table_model import LeadTableModel
from ati.gui.widgets.lead_table_view import LeadTableView
from ati.orchestration.hooks import PipelineHooks


class ResultsPage(QWidget):
    def __init__(self, company_repo: CompanyRepository, hooks: PipelineHooks, parent=None) -> None:
        super().__init__(parent)
        self._company_repo = company_repo
        self._hooks = hooks

        outer = QVBoxLayout(self)
        title = QLabel("Leads")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        outer.addWidget(title)

        filter_row = QHBoxLayout()
        self._text_filter = QLineEdit()
        self._text_filter.setPlaceholderText("Search name/description...")
        self._min_score_spin = QDoubleSpinBox()
        self._min_score_spin.setRange(0, 100)
        self._min_score_spin.setPrefix("Min score: ")
        self._country_filter = QLineEdit()
        self._country_filter.setPlaceholderText("Country")
        self._verified_only = QCheckBox("Verified email only")
        apply_button = QPushButton("Apply Filters")
        apply_button.setObjectName("SecondaryButton")
        apply_button.clicked.connect(self.refresh)
        delete_button = QPushButton("Delete Selected")
        delete_button.setObjectName("DangerButton")
        delete_button.clicked.connect(self._on_delete_selected)
        export_button = QPushButton("Export")
        export_button.clicked.connect(self._on_export)

        filter_row.addWidget(self._text_filter)
        filter_row.addWidget(self._min_score_spin)
        filter_row.addWidget(self._country_filter)
        filter_row.addWidget(self._verified_only)
        filter_row.addWidget(apply_button)
        filter_row.addStretch()
        filter_row.addWidget(delete_button)
        filter_row.addWidget(export_button)
        outer.addLayout(filter_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._model = LeadTableModel()
        self._table_view = LeadTableView(self._model)
        self._table_view.company_selected.connect(self._show_detail)
        splitter.addWidget(self._table_view)

        self._detail_panel = QTextBrowser()
        self._detail_panel.setReadOnly(True)
        self._detail_panel.setOpenExternalLinks(True)
        self._detail_panel.setPlaceholderText("Select a lead to see full details")
        splitter.addWidget(self._detail_panel)
        splitter.setSizes([820, 340])
        # Stretch factor 1: without this, QVBoxLayout has no signal for which item should
        # absorb leftover vertical space and was assigning it to the title QLabel instead
        # (growing it to fill most of the page), leaving the actual table squeezed below a
        # large empty gap.
        outer.addWidget(splitter, 1)

        self.refresh()

    def refresh(self) -> None:
        companies = self._company_repo.list_leads(
            text=self._text_filter.text().strip() or None,
            min_score=self._min_score_spin.value() or None,
            country=self._country_filter.text().strip() or None,
            verified_only=self._verified_only.isChecked(),
            limit=1000,
        )
        self._model.set_companies(companies)

    def show_companies(self, companies: list[Company]) -> None:
        """Used by Search (live results) and History (reopen) to show a specific set
        of companies instead of the default filtered/full listing."""
        self._model.set_companies(companies)

    def append_companies_by_id(self, company_ids: list[int]) -> None:
        """Used by the Search page's live result-batch signal during a running search."""
        companies = [self._company_repo.get_by_id(cid) for cid in company_ids]
        self._model.add_companies([c for c in companies if c is not None])

    def _show_detail(self, company: Company) -> None:
        html = [f"<h2>{company.name}</h2>"]
        location = ", ".join(p for p in [company.city, company.state_region, company.country] if p)
        html.append(
            f"<p><b>Website:</b> {company.website_url or 'unknown'}<br>"
            f"<b>Location:</b> {location or 'unknown'}<br>"
            f"<b>Lead Score:</b> {company.lead_score:.0f}/100</p>"
        )

        if company.ai_summary_data:
            s = company.ai_summary_data
            html.append(
                "<p><b>AI Summary</b><br>"
                f"{s.short_summary}<br>"
                f"<b>Business type:</b> {s.business_type or 'unknown'}<br>"
                f"<b>What they import:</b> {s.what_they_import or 'unknown'}<br>"
                f"<b>Why buy from India:</b> {s.why_buy_from_india or 'unknown'}<br>"
                f"<b>Risk:</b> {s.risk_level} &nbsp; <b>Opportunity:</b> {s.opportunity_level}</p>"
            )

        if company.score_breakdown:
            rows = "".join(
                f"{name.replace('_', ' ').title()}: {factor.contribution:.1f} / {factor.weight:.0f}<br>"
                for name, factor in company.score_breakdown.factors.items()
            )
            html.append(f"<p><b>Score Breakdown</b><br>{rows}</p>")

        if company.contacts:
            rows = ""
            for c in company.contacts:
                label = " - ".join(b for b in [c.name, c.title] if b) or "Contact"
                verified = " (verified)" if c.email_verification_status == "valid" else ""
                channels = " ".join(
                    p for p in [
                        c.phone or "",
                        f"WhatsApp {c.whatsapp}" if c.whatsapp else "",
                    ] if p
                )
                rows += f"{label}: {c.email or 'no email'}{verified} {channels}<br>"
            html.append(f"<p><b>Contacts</b><br>{rows}</p>")

        if company.sources:
            rows = "".join(f'<a href="{s.source_url}">{s.source_url}</a><br>' for s in company.sources)
            html.append(f"<p><b>Sources</b><br>{rows}</p>")

        self._detail_panel.setHtml("".join(html))

    def _on_export(self) -> None:
        companies = self._model.companies()
        if not companies:
            QMessageBox.information(self, "Nothing to export", "There are no leads to export yet.")
            return
        dialog = ExportDialog(default_filename="ati_leads", parent=self)
        if dialog.exec() != ExportDialog.DialogCode.Accepted:
            return

        path = dialog.destination_path()
        columns = dialog.selected_columns()
        fmt = dialog.selected_format()
        try:
            if fmt == "csv":
                export_to_csv(companies, path, columns, hooks=self._hooks)
            elif fmt == "json":
                export_to_json(companies, path, columns, hooks=self._hooks)
            else:
                export_to_excel(companies, path, columns, hooks=self._hooks)
        except OSError as exc:
            QMessageBox.critical(self, "Export failed", str(exc))
            return
        QMessageBox.information(self, "Export complete", f"Saved to {path}")

    def _on_delete_selected(self) -> None:
        company = self._table_view.selected_company()
        if company is None or company.id is None:
            QMessageBox.information(self, "No selection", "Select a lead in the table first.")
            return
        reply = QMessageBox.question(
            self, "Delete lead",
            f"Permanently delete '{company.name}' and its contacts? This cannot be undone.",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._company_repo.delete(company.id)
            self.refresh()
