"""Readers for uploaded Excel files: admin reference data and users' own uploads."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openpyxl


def _norm(s: Any) -> str:
    return " ".join(str(s or "").split()).lower()


@dataclass
class TeamRef:
    """Parsed TEAM_REF workbook (sheets TEAM, WAREHOUSE, PM)."""
    person_team: dict[str, str] = field(default_factory=dict)   # normalised sales person name/code -> team
    person_code: dict[str, str] = field(default_factory=dict)   # normalised sales person name -> short code (CH)
    warehouse_team: dict[str, str] = field(default_factory=dict)
    brand_pm: dict[str, str] = field(default_factory=dict)

    def team_for(self, sales_person: str | None) -> str:
        return self.person_team.get(_norm(sales_person), "") if sales_person else ""

    def code_for(self, sales_person: str | None) -> str:
        return self.person_code.get(_norm(sales_person), "") if sales_person else ""

    def pm_for(self, brand: str | None) -> str:
        return self.brand_pm.get(_norm(brand), "") if brand else ""

    @classmethod
    def load(cls, path: Path | None) -> "TeamRef":
        ref = cls()
        if not path:
            return ref
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        sheets = {ws.title.strip().upper(): ws for ws in wb.worksheets}
        if "TEAM" in sheets:
            for row in sheets["TEAM"].iter_rows(values_only=True):
                code, name, team = (list(row) + [None, None, None])[:3]
                if not team:
                    continue
                for key in (name, code):
                    if key and _norm(key) not in ref.person_team:
                        ref.person_team[_norm(key)] = str(team).strip()
                if name and code:
                    ref.person_code.setdefault(_norm(name), str(code).strip())
        if "WAREHOUSE" in sheets:
            for row in sheets["WAREHOUSE"].iter_rows(values_only=True):
                wh, team = (list(row) + [None, None])[:2]
                if wh and team:
                    ref.warehouse_team[_norm(wh)] = str(team).strip()
        if "PM" in sheets:
            for row in sheets["PM"].iter_rows(values_only=True):
                brand, pm = (list(row) + [None, None])[:2]
                if brand and pm and _norm(brand) != "brand":
                    ref.brand_pm[_norm(brand)] = str(pm).strip()
        wb.close()
        return ref


def read_workbook_preview(path: Path, sheet: str | None = None, max_rows: int = 200,
                          offset: int = 0) -> dict:
    """Return sheet names plus header + rows from one sheet, for the AI to read."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        names = [ws.title for ws in wb.worksheets]
        ws = wb[sheet] if sheet and sheet in names else wb.worksheets[0]
        rows_iter = ws.iter_rows(values_only=True)
        header = None
        rows: list[list[Any]] = []
        total = 0
        for row in rows_iter:
            if header is None:
                if any(v is not None for v in row):
                    header = [str(v) if v is not None else "" for v in row]
                continue
            if not any(v is not None for v in row):
                continue
            if offset <= total < offset + max_rows:
                rows.append([_cell(v) for v in row])
            total += 1
        return {"sheets": names, "sheet": ws.title, "columns": header or [], "rows": rows,
                "total_rows": total, "offset": offset, "truncated": total > offset + len(rows)}
    finally:
        wb.close()


def _cell(v: Any) -> Any:
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v
