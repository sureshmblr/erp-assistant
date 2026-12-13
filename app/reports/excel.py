"""Excel helpers shared by fixed reports.

Every data sheet follows the layout the users already work with: a SUBTOTAL row
above the header, so totals recalculate when Excel filters are applied.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FONT = Font(bold=True, color="FFFFFF")
SUBTOTAL_FILL = PatternFill("solid", fgColor="FFF2CC")
BOLD = Font(bold=True)


@dataclass
class Column:
    header: str
    key: str
    width: int = 14
    number_format: str | None = None
    subtotal: bool = False       # SUBTOTAL(9, ...) above the header
    usd_subtotal: bool = False   # extra SUBTOTAL(...)/rate in the cell to the left


def new_workbook() -> Workbook:
    wb = Workbook()
    wb.remove(wb.active)
    return wb


def write_table_with_subtotals(wb: Workbook, title: str, columns: Sequence[Column], rows: Sequence[dict],
                               usd_rate: float | None = None, note: str | None = None):
    """Row 1: optional note. Row 2: subtotals. Row 3: headers. Row 4+: data (autofilter on)."""
    ws = wb.create_sheet(title=title[:31])
    header_row, first = 3, 4
    last = max(first, first + len(rows) - 1)
    if note:
        ws.cell(row=1, column=1, value=note).font = Font(italic=True, color="666666")
    for ci, col in enumerate(columns, start=1):
        letter = get_column_letter(ci)
        h = ws.cell(row=header_row, column=ci, value=col.header)
        h.fill, h.font = HEADER_FILL, HEADER_FONT
        h.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[letter].width = col.width
        if col.subtotal:
            c = ws.cell(row=2, column=ci, value=f"=SUBTOTAL(9,{letter}{first}:{letter}{last})")
            c.font, c.fill = BOLD, SUBTOTAL_FILL
            c.number_format = col.number_format or "#,##0.00"
            if col.usd_subtotal and usd_rate and ci > 1:
                u = ws.cell(row=2, column=ci - 1,
                            value=f"=SUBTOTAL(9,{letter}{first}:{letter}{last})/{usd_rate}")
                u.font, u.fill = BOLD, SUBTOTAL_FILL
                u.number_format = '"$"#,##0.00'
                ws.cell(row=1, column=ci - 1, value="Subtotal in USD").font = BOLD
                ws.cell(row=1, column=ci, value=f"Subtotal ({col.header})").font = BOLD
    for ri, row in enumerate(rows, start=first):
        for ci, col in enumerate(columns, start=1):
            c = ws.cell(row=ri, column=ci, value=_xl(row.get(col.key)))
            if col.number_format:
                c.number_format = col.number_format
    ws.freeze_panes = ws.cell(row=first, column=1)
    ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(columns))}{last}"
    return ws


def write_summary(ws, start_row: int, title: str, headers: Sequence[str], rows: Sequence[Sequence[Any]],
                  number_formats: dict[int, str] | None = None) -> int:
    """Simple titled block (used on the Index sheet). Returns next free row."""
    ws.cell(row=start_row, column=1, value=title).font = Font(bold=True, size=12)
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=start_row + 1, column=ci, value=h)
        c.fill, c.font = HEADER_FILL, HEADER_FONT
    r = start_row + 2
    for row in rows:
        for ci, v in enumerate(row, start=1):
            c = ws.cell(row=r, column=ci, value=_xl(v))
            if number_formats and ci in number_formats:
                c.number_format = number_formats[ci]
        r += 1
    return r + 1


def to_bytes(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def rows_to_xlsx(columns: Sequence[str], rows: Sequence[dict], title: str = "Data") -> bytes:
    """Plain export of a result table (used for 'download data' on AI answers)."""
    wb = new_workbook()
    cols = [Column(header=c, key=c, width=max(12, min(40, len(c) + 4))) for c in columns]
    write_table_with_subtotals(wb, title, cols, rows)
    return to_bytes(wb)


def _xl(v: Any) -> Any:
    if isinstance(v, (dict, list)):
        return str(v)
    return v
