"""Monthly dashboard (from 'DASHBoard_V1' and 'DASH_BOARD_Format_v1').

Per month of the chosen year, in USD:
  Target Revenue / Target Margin  - uploaded targets (PM_CH_REF_DATA)
  Pipeline      - open quotations at 75% probability whose expected closing date is in the month
  Order Booked  - submitted sales orders dated in the month
  Invoiced / Margin - from the Sales target & performance logic (MEA scope)
  Invoiceable   - what can be delivered now (stock allocation), shown in the current month
  Expected Closing = Invoiced + Invoiceable;  % achievements against the targets
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from .allocation import compute_allocation
from .base import FixedReport, ReportContext, ReportOutput, ReportParam
from .data import Rules, contains_any, f, fetch_doc_lines, fetch_sales_persons, norm, to_date
from .excel import Column, new_workbook, to_bytes, write_table_with_subtotals
from .pipeline import parse_probability
from .sales_performance import compute_sales_lines, pm_code
from ..refdata import MONTHS, load_targets

USD_FMT = '"$"#,##0'
METRICS = ["target", "tmargin", "pipeline", "booked", "invoiced", "margin", "invoiceable"]


def metric_columns() -> list[Column]:
    return [Column("TARGET Revenue", "target", 13, USD_FMT, subtotal=True),
            Column("TARGET Margin", "tmargin", 12, USD_FMT, subtotal=True),
            Column("Pipeline", "pipeline", 12, USD_FMT, subtotal=True),
            Column("Order Booked", "booked", 12, USD_FMT, subtotal=True),
            Column("Invoiced", "invoiced", 12, USD_FMT, subtotal=True),
            Column("Margin", "margin", 11, USD_FMT, subtotal=True),
            Column("Invoiceable", "invoiceable", 12, USD_FMT, subtotal=True),
            Column("Expected Closing (Invoiced+Invoiceable)", "expected", 15, USD_FMT, subtotal=True),
            Column("% TR- Achievement", "tr", 10, "0.0"), Column("% TM- Achievement", "tm", 10, "0.0")]


def finish(row: dict) -> dict:
    for m in METRICS:
        row[m] = round(row.get(m, 0.0), 2)
    row["expected"] = round(row["invoiced"] + row["invoiceable"], 2)
    row["tr"] = round(row["invoiced"] / row["target"] * 100, 1) if row["target"] else None
    row["tm"] = round(row["margin"] / row["tmargin"] * 100, 1) if row["tmargin"] else None
    return row


class DashboardReport(FixedReport):
    id = "dashboard"
    title = "Monthly dashboard"
    description = ("Target vs pipeline, orders booked, invoiced, margin and invoiceable per month, for all "
                   "teams, each team, each brand, brand by team, product managers and the current month.")
    allowed_roles = {"Sales Manager"}

    def __init__(self):
        self.params = [ReportParam("year", "Year", "text", None, help="Default: current year")]

    async def run(self, ctx: ReportContext) -> ReportOutput:
        warnings: list[str] = []
        today = date.today()
        year = int(ctx.params.get("year") or today.year)
        start, end = f"{year}-01-01", f"{year}-12-31"
        rules = Rules.load()
        sr = rules.get("sales", {})
        usd = rules.usd

        # cell[(month, team, brand, pm)][metric] += value
        cell: dict[tuple, dict] = defaultdict(lambda: defaultdict(float))

        sales, _, teamref = await compute_sales_lines(ctx, "MEA", start, end, warnings)
        for ln in sales:
            if ln.date:
                k = (ln.date.month, ln.team or "(no team)", ln.brand or "(no brand)", pm_code(ln.pm))
                cell[k]["invoiced"] += ln.net_usd
                cell[k]["margin"] += ln.margin_usd

        def excluded(company, customer, sp, brand) -> bool:
            return (contains_any(company, sr.get("exclude_companies", []))
                    or contains_any(customer, rules.get("exclude_customers", []))
                    or contains_any(sp, sr.get("exclude_sales_persons", []))
                    or pm_code(teamref.pm_for(brand)).upper() in [c.upper() for c in sr.get("exclude_pm_codes", [])])

        # Orders booked
        sodt = ctx.field_map["sales_order"]["doctype"]
        so_filters = [[sodt, "docstatus", "=", 1], [sodt, ctx.field_map["sales_order"]["fields"]["date"], ">=", start],
                      [sodt, ctx.field_map["sales_order"]["fields"]["date"], "<=", end]]
        so_rows = await fetch_doc_lines(ctx, "sales_order", so_filters, warnings,
                                        parent_keys=("date", "company", "customer", "customer_name"),
                                        item_keys=("brand", "net_amount"))
        so_sp = await fetch_sales_persons(ctx, "sales_order", so_filters, warnings)
        for r in so_rows:
            sp, brand, d = so_sp.get(r["name"], ""), r.get("i_brand") or "", to_date(r.get("date"))
            if not d or excluded(r.get("company"), r.get("customer_name") or r.get("customer"), sp, brand):
                continue
            k = (d.month, teamref.team_for(sp) or "(no team)", brand or "(no brand)", pm_code(teamref.pm_for(brand)))
            cell[k]["booked"] += f(r.get("i_net_amount")) / usd

        # Pipeline (open, 75%, closing in the month)
        prob = float(rules.get("pipeline_probability_for_dashboard", 75))
        qfm = ctx.field_map["quotation"]
        qdt = qfm["doctype"]
        q_filters = [[qdt, "docstatus", "=", 1], [qdt, "status", "in", qfm.get("open_statuses", ["Open"])]]
        q_rows = await fetch_doc_lines(ctx, "quotation", q_filters, warnings,
                                       parent_keys=("probability", "expected_closing_date", "company", "customer_name"),
                                       item_keys=("brand", "net_amount"))
        q_sp = await fetch_sales_persons(ctx, "quotation", q_filters, warnings)
        for r in q_rows:
            d = to_date(r.get("expected_closing_date"))
            if not d or d.year != year or parse_probability(r.get("probability")) != prob:
                continue
            sp, brand = q_sp.get(r["name"], ""), r.get("i_brand") or ""
            if excluded(r.get("company"), r.get("customer_name"), sp, brand):
                continue
            k = (d.month, teamref.team_for(sp) or "(no team)", brand or "(no brand)", pm_code(teamref.pm_for(brand)))
            cell[k]["pipeline"] += f(r.get("i_net_amount")) / usd

        # Invoiceable now (current month only)
        if year == today.year:
            *_, allocs, _ = await compute_allocation(ctx, "MEA", warnings)
            for a in allocs:
                ln = a.line
                if a.ready > 0:
                    k = (today.month, ln.team or "(no team)", ln.brand or "(no brand)", pm_code(ln.pm))
                    cell[k]["invoiceable"] += a.ready * ln.net_rate / usd

        targets = load_targets(ctx.storage.refdata_path("targets"))
        if not targets:
            warnings.append("Targets (PM_CH_REF_DATA) have not been uploaded, so target columns are empty.")
        for t in targets:
            k = (t["month"], t["team"] or "(no team)", t["brand"] or "(no brand)", t["pm"])
            cell[k]["target"] += t["target"]
            cell[k]["tmargin"] += t["margin"]

        def rollup(keyfn) -> dict:
            out: dict = defaultdict(lambda: defaultdict(float))
            for k, vals in cell.items():
                g = keyfn(k)
                if g is None:
                    continue
                for m, v in vals.items():
                    out[g][m] += v
            return out

        def rows_for(groups: dict, labels: list[str]) -> list[dict]:
            rows = []
            for g in sorted(groups, key=lambda x: tuple(str(v) for v in x)):
                row = {f"k{i}": v for i, v in enumerate(g[:-1])}
                row["month"] = MONTHS[g[-1] - 1]
                row.update(groups[g])
                rows.append(finish(row))
            return rows

        def sheet(title, labels, groups, note=None):
            cols = [Column(lbl, f"k{i}", 16) for i, lbl in enumerate(labels)] + [Column("Month", "month", 8)]
            write_table_with_subtotals(wb, title, cols + metric_columns(), rows_for(groups, labels), note=note)

        display: dict[str, str] = {}

        def canon(s):  # targets and ERPNext may spell names in different case: group case-insensitively
            if not s:
                return s
            return display.setdefault(norm(s), s)
        wb = new_workbook()
        sheet("Total Achievement", [], rollup(lambda k: (k[0],)), note=f"All teams, {year}, USD")
        sheet("Team Achievement", ["TEAM"], rollup(lambda k: (canon(k[1]), k[0])))
        sheet("Total Brand Achievement", ["Brand"], rollup(lambda k: (canon(k[2]), k[0])))
        sheet("BRAND Achievement", ["Brand", "TEAM"], rollup(lambda k: (canon(k[2]), canon(k[1]), k[0])))
        sheet("PM wise", ["PM"], rollup(lambda k: (canon(k[3]) or "(no PM)", k[0])))
        if year == today.year:
            sheet("Current Month", ["TEAM"], rollup(lambda k: (canon(k[1]), k[0]) if k[0] == today.month else None),
                  note=f"{MONTHS[today.month - 1]} {year}, all teams")
        if warnings:
            ws = wb.create_sheet("Notes")
            for i, w in enumerate(warnings, 1):
                ws.cell(row=i, column=1, value=w)

        tot = rollup(lambda k: ("all",))[("all",)]
        pct = f" ({tot['invoiced'] / tot['target'] * 100:.1f}%)" if tot["target"] else ""
        summary = (f"{year} to date (USD): target {tot['target']:,.0f}, invoiced {tot['invoiced']:,.0f}{pct}, "
                   f"margin {tot['margin']:,.0f}, booked {tot['booked']:,.0f}, 75% pipeline {tot['pipeline']:,.0f}, "
                   f"invoiceable now {tot['invoiceable']:,.0f}.")
        return ReportOutput(f"Dashboard_{year}_{today.isoformat()}.xlsx", to_bytes(wb), summary, warnings)
