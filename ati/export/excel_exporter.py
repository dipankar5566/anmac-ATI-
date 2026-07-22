"""Excel (.xlsx) export with user-selectable columns (see ati.export.columns)."""

from __future__ import annotations

from pathlib import Path

import openpyxl
from openpyxl.styles import Font

from ati.core.models import Company
from ati.export.columns import DEFAULT_COLUMNS, EXPORT_COLUMNS
from ati.orchestration.hooks import HOOK_PRE_EXPORT, PipelineHooks


def export_to_excel(
    companies: list[Company], path: Path, columns: list[str] | None = None, hooks: PipelineHooks | None = None
) -> None:
    if hooks:
        hooks.run(HOOK_PRE_EXPORT, companies)
    selected = [key for key in (columns or DEFAULT_COLUMNS) if key in EXPORT_COLUMNS]

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Leads"

    sheet.append([EXPORT_COLUMNS[key][0] for key in selected])
    for cell in sheet[1]:
        cell.font = Font(bold=True)

    for company in companies:
        sheet.append([EXPORT_COLUMNS[key][1](company) for key in selected])

    for column_cells in sheet.columns:
        longest = max((len(str(cell.value)) if cell.value is not None else 0) for cell in column_cells)
        sheet.column_dimensions[column_cells[0].column_letter].width = min(60, max(10, longest + 2))

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(str(path))
