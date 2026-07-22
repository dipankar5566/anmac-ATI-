"""JSON export with user-selectable columns (see ati.export.columns): one JSON object per company."""

from __future__ import annotations

import json
from pathlib import Path

from ati.core.models import Company
from ati.export.columns import DEFAULT_COLUMNS, EXPORT_COLUMNS
from ati.orchestration.hooks import HOOK_PRE_EXPORT, PipelineHooks


def export_to_json(
    companies: list[Company], path: Path, columns: list[str] | None = None, hooks: PipelineHooks | None = None
) -> None:
    if hooks:
        hooks.run(HOOK_PRE_EXPORT, companies)
    selected = [key for key in (columns or DEFAULT_COLUMNS) if key in EXPORT_COLUMNS]

    data = [
        {EXPORT_COLUMNS[key][0]: EXPORT_COLUMNS[key][1](company) for key in selected}
        for company in companies
    ]

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
