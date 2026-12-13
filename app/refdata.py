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


MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def load_targets(path: Path | None) -> list[dict]:
    """PM_CH_REF_DATA: Team | Type | PM | CH | Country | Brand | Month | Quarter | Target (USD) |
    Margin Rate | Margin Value (USD). Returns rows with a numeric 'month' (1-12)."""
    if not path:
        return []
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        rows = ws.iter_rows(values_only=True)
        header = [_norm(h) for h in next(rows, [])]

        def col(*names):
            for n in names:
                for i, h in enumerate(header):
                    if h.startswith(n):
                        return i
            return None
        idx = {k: col(*v) for k, v in {
            "team": ("team",), "type": ("type",), "pm": ("pm",), "ch": ("ch",), "country": ("country",),
            "brand": ("brand",), "month": ("month",), "target": ("target",), "margin": ("margin value",),
        }.items()}
        out = []
        for r in rows:
            if not r or all(v is None for v in r):
                continue
            get = lambda k: r[idx[k]] if idx[k] is not None and idx[k] < len(r) else None  # noqa: E731
            m = str(get("month") or "").strip().upper()[:3]
            if m not in MONTHS:
                continue
            out.append({"team": str(get("team") or "").strip(), "type": str(get("type") or "").strip(),
                        "pm": str(get("pm") or "").strip(), "ch": str(get("ch") or "").strip(),
                        "country": str(get("country") or "").strip(), "brand": str(get("brand") or "").strip(),
                        "month": MONTHS.index(m) + 1, "target": float(get("target") or 0),
                        "margin": float(get("margin") or 0)})
        return out
    finally:
        wb.close()


def load_stock_contacts(path: Path | None) -> tuple[dict[str, set[str]], list[dict]]:
    """SHRSTCK workbook. Sheet 'Index': brand | Category_L1 | Category_L2 | Category_L3.
    Sheet 'Data to share stock': ... Email ID | one column per category marked 'x'.
    Returns (brand -> categories, contacts with their permitted categories)."""
    if not path:
        return {}, []
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = {_norm(ws.title): ws for ws in wb.worksheets}
        brand_cats: dict[str, set[str]] = {}
        idx = sheets.get("index")
        if idx is not None:
            for i, row in enumerate(idx.iter_rows(values_only=True)):
                if i == 0 or not row or not row[0]:
                    continue
                cats = {str(c).strip() for c in row[1:4] if c}
                brand_cats.setdefault(_norm(row[0]), set()).update(cats)
        contacts: list[dict] = []
        data = next((ws for name, ws in sheets.items() if name.startswith("data")), None)
        if data is not None:
            rows = data.iter_rows(values_only=True)
            header = [str(h).strip() if h is not None else "" for h in next(rows, [])]
            nh = [_norm(h) for h in header]
            email_i = next((i for i, h in enumerate(nh) if "email" in h), None)
            cat_start = (email_i + 1) if email_i is not None else len(header)

            def col(name):
                return next((i for i, h in enumerate(nh) if h.startswith(name)), None)
            name_i, comp_i, team_i, country_i = col("contact"), col("company"), col("team"), col("country")
            seen = set()
            for r in rows:
                if not r or email_i is None or email_i >= len(r) or not r[email_i]:
                    continue
                email = str(r[email_i]).strip()
                cats = {header[i] for i in range(cat_start, min(len(header), len(r)))
                        if header[i] and str(r[i] or "").strip().lower() == "x"}
                key = (email.lower(), frozenset(cats))
                if key in seen:
                    continue
                seen.add(key)
                g = lambda i: str(r[i]).strip() if i is not None and i < len(r) and r[i] else ""  # noqa: E731
                contacts.append({"email": email, "name": g(name_i), "company": g(comp_i), "team": g(team_i),
                                 "country": g(country_i), "categories": cats})
        return brand_cats, contacts
    finally:
        wb.close()
