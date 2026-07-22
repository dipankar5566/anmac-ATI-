"""CSV export with user-selectable columns (see ati.export.columns)."""

from __future__ import annotations

import csv
from pathlib import Path

from ati.core.models import Company
from ati.export.columns import DEFAULT_COLUMNS, EXPORT_COLUMNS
from ati.orchestration.hooks import HOOK_PRE_EXPORT, PipelineHooks


def export_to_csv(
    companies: list[Company], path: Path, columns: list[str] | None = None, hooks: PipelineHooks | None = None
) -> None:
    if hooks:
        hooks.run(HOOK_PRE_EXPORT, companies)
    selected = [key for key in (columns or DEFAULT_COLUMNS) if key in EXPORT_COLUMNS]

    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so the file opens with correct encoding directly in Excel on Windows.
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([EXPORT_COLUMNS[key][0] for key in selected])
        for company in companies:
            writer.writerow([EXPORT_COLUMNS[key][1](company) for key in selected])
