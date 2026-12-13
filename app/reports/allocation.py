"""MEA / India stock allocation (from 'AutoAllocationMEA_v8').

Open sales-order lines are served FIFO by submission date & time (falling back to the order
date). Stock is picked from warehouses in this order: the customer's team warehouses, GENERAL
warehouses of the order's company, other warehouses of that company, then any warehouse not
marked NOT IN USE (TEAM_REF > WAREHOUSE). Draft orders and the configured skip list are shown
but not allocated. Incoming purchase-order quantities are then allocated FIFO to what is still
waiting ("Allocation against GRN").
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from openpyxl.styles import PatternFill

from ..refdata import TeamRef
from .base import FixedReport, ReportContext, ReportOutput, ReportParam
from .data import (Allocation, POLine, Rules, SOLine, allocate, load_items, load_open_purchase_orders,
                   load_open_sales_orders, load_stock, norm)
from .excel import Column, new_workbook, to_bytes, write_table_with_subtotals

FILLS = {"red": PatternFill("solid", fgColor="F8CBAD"), "green": PatternFill("solid", fgColor="C6EFCE"),
         "yellow": PatternFill("solid", fgColor="FFEB9C")}
Q, V = "#,##0.##", "#,##0.00"

COLUMNS = [
    Column("Product Mgr", "pm", 14), Column("Team", "team", 10), Column("Sales person", "sales_person", 16),
    Column("Company", "company", 18), Column("Status", "status", 14), Column("Date", "date", 11, "yyyy-mm-dd"),
    Column("SO Number", "so", 18), Column("Customer Name", "customer", 24), Column("Brand", "brand", 12),
    Column("Item code", "item_code", 16), Column("Part number", "part", 16), Column("Description", "description", 30),
    Column("Commit Date", "commit", 11, "yyyy-mm-dd"), Column("ETA", "eta", 14), Column("ETA History", "eta_history", 18),
    Column("SO Qty", "so_qty", 8, Q, subtotal=True), Column("Delivered Qty", "delivered", 9, Q, subtotal=True),
    Column("Yet to deliver", "ytd", 9, Q, subtotal=True), Column("Ready to deliver", "ready", 9, Q, subtotal=True),
    Column("Bal to deliver", "bal", 9, Q, subtotal=True), Column("Available Qty", "avail", 9, Q),
    Column("New Available Qty", "new_avail", 9, Q), Column("Total Available Qty", "t_avail", 9, Q),
    Column("Total yet to Deliver", "t_ytd", 9, Q), Column("Total OPEN yet to Deliver", "t_open", 9, Q),
    Column("Net Stock1", "net1", 9, Q), Column("Total to take GRN", "t_grn", 9, Q), Column("Net Stock2", "net2", 9, Q),
    Column("Allocation against GRN", "grn_alloc", 9, Q, subtotal=True),
    Column("Unit Price", "unit", 11, V),
    Column("Invoiceable Value", "invoiceable", 13, V, subtotal=True, usd_subtotal=False),
    Column("Backlog Value", "backlog", 13, V, subtotal=True),
    Column("Warehouse & Qty", "picks", 30), Column("PO ref", "po_ref", 40),
]


def po_reference(line: SOLine, pos_by_so: dict[str, list[POLine]], so_by_customer_po: dict[str, str]) -> str:
    """Vendor PO linked to the sales order; for internal suppliers follow the inter-company chain once."""
    refs = []
    for p in pos_by_so.get(line.so, []):
        target = p
        if p.internal:
            other_so = so_by_customer_po.get(p.po)
            chained = pos_by_so.get(other_so or "", [])
            if chained:
                target = chained[0]
        ref = f"{target.date or ''} {target.po} {target.supplier_name or target.supplier} ({target.status})".strip()
        if ref not in refs:
            refs.append(ref)
    return "; ".join(refs)


def allocation_rows(allocs: list[Allocation], items, open_pos: list[POLine], all_pos: list[POLine],
                    so_by_customer_po: dict[str, str]) -> list[dict]:
    t_avail, t_ytd, t_open = defaultdict(float), defaultdict(float), defaultdict(float)
    seen_avail = {}
    for a in allocs:
        code = a.line.item_code
        seen_avail.setdefault(code, a.available_before)
        t_ytd[code] += a.line.yet_to_deliver
        if a.allocate:
            t_open[code] += a.line.yet_to_deliver
    t_avail.update(seen_avail)
    t_grn = defaultdict(float)
    for p in open_pos:
        t_grn[p.item_code] += p.to_receive
    pos_by_so = defaultdict(list)
    for p in all_pos:
        if p.sales_order:
            pos_by_so[p.sales_order].append(p)
    rows = []
    for a in allocs:
        ln, it = a.line, items[a.line.item_code]
        net1 = t_avail[ln.item_code] - t_open[ln.item_code]
        rows.append({
            "pm": ln.pm, "team": ln.team, "sales_person": ln.sales_person, "company": ln.company,
            "status": ln.status, "date": ln.date, "so": ln.so, "customer": ln.customer_name or ln.customer,
            "brand": ln.brand or it.brand, "item_code": ln.item_code, "part": it.part_number,
            "description": it.description, "commit": ln.delivery_date, "eta": "", "eta_history": ln.eta_history,
            "so_qty": ln.qty, "delivered": ln.delivered, "ytd": ln.yet_to_deliver, "ready": a.ready,
            "bal": a.bal_to_deliver, "avail": a.available_before, "new_avail": a.available_after,
            "t_avail": t_avail[ln.item_code], "t_ytd": t_ytd[ln.item_code], "t_open": t_open[ln.item_code],
            "net1": net1, "t_grn": t_grn[ln.item_code], "net2": net1 + t_grn[ln.item_code],
            "grn_alloc": a.grn_alloc or None, "unit": ln.net_rate,
            "invoiceable": round(a.ready * ln.net_rate, 2), "backlog": round(a.bal_to_deliver * ln.net_rate, 2),
            "picks": ", ".join(f"{w}: {q:g}" for w, q in a.picks),
            "po_ref": po_reference(ln, pos_by_so, so_by_customer_po),
            "_colour": a.status_colour, "_allocate": a.allocate,
        })
    return rows


async def compute_allocation(ctx: ReportContext, region: str, warnings: list[str]):
    """Shared by the allocation, dashboard and stock-offer reports."""
    rules = Rules.load()
    teamref = TeamRef.load(ctx.storage.refdata_path("team_ref"))
    if not teamref.person_team:
        warnings.append("TEAM_REF has not been uploaded: teams, product managers and team warehouse "
                        "preference are not applied.")
    stock = await load_stock(ctx, rules, region, warnings)
    lines = await load_open_sales_orders(ctx, rules, region, teamref, warnings)
    open_pos = await load_open_purchase_orders(ctx, rules, region, warnings)
    allocs, leftover = allocate(lines, stock, teamref, rules, open_pos)
    return rules, teamref, stock, lines, open_pos, allocs, leftover


class AllocationReport(FixedReport):
    id = "allocation"
    title = "Stock allocation (MEA / India)"
    description = ("FIFO allocation of stock to open sales orders with warehouse preference, ready / backlog "
                   "quantities and values, GRN netting and PO references; sheets per team and product manager.")
    allowed_roles = {"Stock Manager", "Sales Manager", "Accounts Manager"}

    def __init__(self):
        self.params = [ReportParam("region", "Region", "select", "MEA", options=["MEA", "India"])]

    async def run(self, ctx: ReportContext) -> ReportOutput:
        region = ctx.params.get("region") or "MEA"
        warnings: list[str] = []
        rules, teamref, stock, lines, open_pos, allocs, _ = await compute_allocation(ctx, region, warnings)
        all_pos = await load_open_purchase_orders(ctx, rules, None, warnings, all_statuses=True)
        items = await load_items(ctx, {ln.item_code for ln in lines}, warnings)
        so_by_customer_po = {ln.customer_po: ln.so for ln in lines if ln.customer_po}
        rows = allocation_rows(allocs, items, open_pos, all_pos, so_by_customer_po)

        wb = new_workbook()
        main = f"{region} Allocation_ALL"

        def sheet(title, data, note=None):
            ws = write_table_with_subtotals(wb, title, COLUMNS, data, usd_rate=None, note=note)
            self._usd_and_colour(ws, data, rules.usd)

        sheet(main, rows, note="Green = fully available, yellow = partly, red = no stock. "
                               "Draft and skipped orders are listed but not allocated.")
        for team in sorted({r["team"] for r in rows if r["team"]}):
            sheet(f"TEAM {team}"[:31], [r for r in rows if r["team"] == team])
        for pm in sorted({r["pm"] for r in rows if r["pm"]}):
            sheet(f"PM {pm}"[:31], [r for r in rows if r["pm"] == pm])
        if warnings:
            ws = wb.create_sheet("Notes")
            for i, w in enumerate(warnings, 1):
                ws.cell(row=i, column=1, value=w)

        inv = sum(r["invoiceable"] for r in rows)
        backlog = sum(r["backlog"] for r in rows)
        colours = defaultdict(int)
        for r in rows:
            colours[r["_colour"]] += 1
        summary = (f"{region}: {len(rows)} open order lines. Invoiceable now {inv:,.2f} "
                   f"(USD {inv / rules.usd:,.2f}); backlog {backlog:,.2f} (USD {backlog / rules.usd:,.2f}). "
                   f"Fully available {colours['green']}, partly {colours['yellow']}, no stock {colours['red']}.")
        return ReportOutput(f"Allocation_{region}_{date.today().isoformat()}.xlsx", to_bytes(wb), summary, warnings)

    @staticmethod
    def _usd_and_colour(ws, data, usd):
        keys = [c.key for c in COLUMNS]
        for key in ("invoiceable", "backlog"):
            ci = keys.index(key) + 1
            letter = ws.cell(row=2, column=ci).column_letter
            ws.cell(row=1, column=ci, value=f'=SUBTOTAL(9,{letter}4:{letter}{max(4, 3 + len(data))})/{usd}')
            ws.cell(row=1, column=ci).number_format = '"$"#,##0.00'
        for i, r in enumerate(data, start=4):
            fill = FILLS[r["_colour"]]
            for ci in range(1, 8):
                ws.cell(row=i, column=ci).fill = fill
