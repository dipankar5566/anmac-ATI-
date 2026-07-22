"""Unit tests for Excel/CSV/JSON exporters: correct row counts and that only the
user-selected columns end up in the output.
"""

from __future__ import annotations

import json
from pathlib import Path

import openpyxl

from ati.core.models import AiSummary, Company, Contact
from ati.export.columns import EXPORT_COLUMNS
from ati.export.csv_exporter import export_to_csv
from ati.export.excel_exporter import export_to_excel
from ati.export.json_exporter import export_to_json


def _sample_companies() -> list[Company]:
    return [
        Company(
            name="Nordic Foods AB", country="Sweden", city="Stockholm", lead_score=82.5,
            contacts=[Contact(
                name="Anna Berg", title="Procurement Manager", title_rank=0,
                email="anna@nordicfoods.se", phone="+46812345",
            )],
            ai_summary_data=AiSummary(
                business_type="organic distributor",
                why_buy_from_india="Growing demand for millets",
            ),
        ),
        Company(name="Baltic Imports", country="Latvia", city="Riga", lead_score=61.0),
    ]


def test_export_to_excel_writes_correct_row_count(tmp_path: Path):
    path = tmp_path / "leads.xlsx"
    export_to_excel(_sample_companies(), path)

    workbook = openpyxl.load_workbook(path)
    sheet = workbook.active
    assert sheet.max_row == 3  # header + 2 companies


def test_export_to_excel_respects_selected_columns(tmp_path: Path):
    path = tmp_path / "leads.xlsx"
    export_to_excel(_sample_companies(), path, columns=["name", "country"])

    workbook = openpyxl.load_workbook(path)
    sheet = workbook.active
    headers = [cell.value for cell in sheet[1]]
    assert headers == ["Company Name", "Country"]


def test_export_to_csv_writes_correct_row_count(tmp_path: Path):
    path = tmp_path / "leads.csv"
    export_to_csv(_sample_companies(), path)
    lines = path.read_text(encoding="utf-8-sig").strip().splitlines()
    assert len(lines) == 3  # header + 2 rows


def test_export_to_json_contains_only_selected_fields(tmp_path: Path):
    path = tmp_path / "leads.json"
    export_to_json(_sample_companies(), path, columns=["name", "lead_score"])
    data = json.loads(path.read_text(encoding="utf-8"))

    assert len(data) == 2
    assert set(data[0].keys()) == {"Company Name", "Lead Score"}
    assert data[0]["Company Name"] == "Nordic Foods AB"


def test_best_contact_column_getters_read_from_top_ranked_contact():
    company = _sample_companies()[0]
    assert EXPORT_COLUMNS["best_contact_email"][1](company) == "anna@nordicfoods.se"
    assert EXPORT_COLUMNS["best_contact_title"][1](company) == "Procurement Manager"


def test_best_contact_column_getters_return_empty_string_without_a_ranked_contact():
    company = _sample_companies()[1]  # no contacts at all
    assert EXPORT_COLUMNS["best_contact_email"][1](company) == ""
