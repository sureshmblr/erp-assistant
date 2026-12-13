"""Pipeline report (from 'PIPELINE reports ALL_v1').

Sheets:
  Index    A) quotes per TEAM x quoted month (count, amount)
           B) quotes per TEAM x quoted month x BRAND (count, brand amount)
  75% / 50% / 10% / All
           open quotations, one row per quotation item, in the agreed column format,
           with SUBTOTAL formulas on top (company currency and USD).
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date

from ..refdata import TeamRef
from .base import FixedReport, ReportContext, ReportOutput, ReportParam
from .excel import Column, new_workbook, to_bytes, write_summary, write_table_with_subtotals

PIPELINE_COLUMNS = [
    Column("Date", "date", 12, "yyyy-mm-dd"),
    Column("Quote to", "quote_to", 22),
    Column("Status", "status", 10),
    Column("ID", "name", 20),
    Column("Probabilities", "probability", 11),
    Column("Product Manager", "pm", 16),
    Column("Country", "country", 12),
    Column("Sales person", "sales_person", 18),
    Column("TEAM", "team", 10),
    Column("Month of Expected closing date", "closing_month", 12),
    Column("Closing date", "closing_date", 12, "yyyy-mm-dd"),
    Column("Brand", "brand", 16),
    Column("Net Amount (Company Currency) (Quotation Item)", "net_amount", 18, "#,##0.00",
           subtotal=True, usd_subtotal=True),
    Column("Customer name", "customer_name", 26),
    Column("Project", "project", 18),
    Column("Part number", "part_number", 18),
    Column("Item Name", "item_name", 24),
    Column("Qty", "qty", 8, "#,##0", subtotal=True),
    Column("Net Rate (Company Currency) (Quotation Item)", "net_rate", 16, "#,##0.00"),
    Column("Description", "description", 40),
]


def parse_probability(v) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v) * 100 if 0 < float(v) <= 1 else float(v)
    m = re.search(r"\d+(\.\d+)?", str(v))
    return float(m.group()) if m else None


def _month(v) -> str:
    s = str(v or "")
    return s[:7] if re.match(r"\d{4}-\d{2}", s) else ""


def _to_date(v):
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return v


class PipelineReport(FixedReport):
    id = "pipeline"
    title = "Pipeline report"
    description = ("Quotations by team, month and brand, plus open pipeline lists at 75%, 50% and 10% "
                   "probability, with live subtotals in company currency and USD.")
    allowed_roles = {"Sales User", "Sales Manager", "Sales Master Manager"}

    def __init__(self):
        self.params = [
            ReportParam("from_date", "Quotes from", "date", None, help="Default: org pipeline_from_date"),
            ReportParam("team", "Team (blank = all)", "text", ""),
        ]

    async def run(self, ctx: ReportContext) -> ReportOutput:
        fm = ctx.field_map["quotation"]
        dt, item_dt, team_dt = fm["doctype"], fm["item_table"], fm["sales_team_table"]
        warnings: list[str] = []
        from_date = ctx.params.get("from_date") or ctx.org.get("pipeline_from_date", "2026-01-01")
        team_filter = (ctx.params.get("team") or "").strip().lower()
        usd_rate = float(ctx.org.get("usd_rate", 3.67))
        teamref = TeamRef.load(ctx.storage.refdata_path("team_ref"))
        if not teamref.person_team:
            warnings.append("TEAM_REF has not been uploaded, so TEAM and Product Manager columns are blank.")

        # Validate mapped field names against the live doctypes; skip unknown ones.
        parent_fields = await self._existing(ctx, dt, fm["fields"], warnings)
        item_fields = await self._existing(ctx, item_dt, {k: v for k, v in fm["item_fields"].items() if k in (
            "brand", "part_number", "item_name", "qty", "net_rate", "net_amount", "description")}, warnings)
        team_fields = await self._existing(ctx, team_dt, fm["sales_team_fields"], warnings)

        fields = ["name"] + [f"{v} as {k}" for k, v in parent_fields.items()]
        fields += [f"`tab{item_dt}`.{v} as item_{k}" for k, v in item_fields.items()]
        filters = [[dt, "docstatus", "!=", 2]]
        if "date" in parent_fields:
            filters.append([dt, parent_fields["date"], ">=", from_date])
        rows = await ctx.adapter.list_all(ctx.erp, dt, fields=fields, filters=filters,
                                          order_by=f"`tab{dt}`.name asc")

        sales_person: dict[str, str] = {}
        if "sales_person" in team_fields:
            tf = ["name", f"`tab{team_dt}`.{team_fields['sales_person']} as sales_person"]
            if "allocated_percentage" in team_fields:
                tf.append(f"`tab{team_dt}`.{team_fields['allocated_percentage']} as pct")
            best: dict[str, float] = {}
            for r in await ctx.adapter.list_all(ctx.erp, dt, fields=tf, filters=filters):
                sp, pct = r.get("sales_person"), float(r.get("pct") or 0)
                if sp and (r["name"] not in best or pct > best[r["name"]]):
                    best[r["name"]], sales_person[r["name"]] = pct, sp

        lines = []
        for r in rows:
            sp = sales_person.get(r["name"], "")
            brand = r.get("item_brand") or ""
            line = {
                "name": r["name"], "date": _to_date(r.get("date")), "quote_to": r.get("quote_to"),
                "status": r.get("status"), "probability": parse_probability(r.get("probability")),
                "country": r.get("country"), "sales_person": sp, "team": teamref.team_for(sp),
                "pm": teamref.pm_for(brand), "closing_date": _to_date(r.get("expected_closing_date")),
                "closing_month": _month(r.get("expected_closing_date")), "brand": brand,
                "net_amount": float(r.get("item_net_amount") or 0), "customer_name": r.get("customer_name"),
                "project": r.get("project"), "part_number": r.get("item_part_number"),
                "item_name": r.get("item_item_name"), "qty": r.get("item_qty"),
                "net_rate": r.get("item_net_rate"), "description": _plain(r.get("item_description")),
                "quote_month": _month(r.get("date")), "quote_total": float(r.get("net_total") or 0),
            }
            if team_filter and line["team"].lower() != team_filter:
                continue
            lines.append(line)

        wb = new_workbook()
        self._index_sheet(wb, lines, from_date)
        open_statuses = set(fm.get("open_statuses", ["Open"]))
        open_lines = sorted((ln for ln in lines if ln["status"] in open_statuses),
                            key=lambda ln: (str(ln["closing_date"] or "9999"), ln["name"]))
        for label, prob in (("75%", 75), ("50%", 50), ("10%", 10), ("All", None)):
            sel = [ln for ln in open_lines if prob is None or ln["probability"] == prob]
            write_table_with_subtotals(wb, label, PIPELINE_COLUMNS, sel, usd_rate=usd_rate,
                                       note=f"Open quotations{'' if prob is None else f' at {prob}% probability'}"
                                            f" from {from_date}")
        if warnings:
            ws = wb.create_sheet("Notes")
            for i, w in enumerate(warnings, start=1):
                ws.cell(row=i, column=1, value=w)

        quotes = {ln["name"] for ln in lines}
        open_amt = sum(ln["net_amount"] for ln in open_lines)
        by_prob = defaultdict(float)
        for ln in open_lines:
            by_prob[ln["probability"]] += ln["net_amount"]
        cur = ctx.org.get("company_currency", "")
        summary = (f"{len(quotes)} quotations since {from_date} ({len(lines)} item lines). "
                   f"Open pipeline {cur} {open_amt:,.2f} (USD {open_amt / usd_rate:,.2f}); "
                   f"75%: {by_prob[75.0]:,.2f}, 50%: {by_prob[50.0]:,.2f}, 10%: {by_prob[10.0]:,.2f}.")
        return ReportOutput(filename=f"Pipeline_{date.today().isoformat()}.xlsx", content=to_bytes(wb),
                            summary=summary, warnings=warnings)

    async def _existing(self, ctx: ReportContext, doctype: str, mapping: dict, warnings: list[str]) -> dict:
        try:
            meta = await ctx.adapter.describe(ctx.erp, doctype)
            names = {f["name"] for f in meta["fields"]} | {"name", "docstatus", "creation", "modified", "owner"}
        except Exception:  # noqa: BLE001 - if meta is unavailable, trust the map
            return {k: v for k, v in mapping.items() if v}
        out = {}
        for k, v in mapping.items():
            if not v:
                continue
            if v in names:
                out[k] = v
            else:
                warnings.append(f"Field '{v}' ({k}) not found on {doctype}; column left blank. "
                                f"Update config/field_map.json.")
        return out

    @staticmethod
    def _index_sheet(wb, lines: list[dict], from_date: str):
        ws = wb.create_sheet("Index")
        quotes: dict[str, dict] = {}
        for ln in lines:
            quotes.setdefault(ln["name"], ln)
        a = defaultdict(lambda: [0, 0.0])
        for q in quotes.values():
            k = (q["team"] or "(no team)", q["quote_month"])
            a[k][0] += 1
            a[k][1] += q["quote_total"]
        b_quotes = defaultdict(set)
        b_amt = defaultdict(float)
        for ln in lines:
            k = (ln["team"] or "(no team)", ln["quote_month"], ln["brand"] or "(no brand)")
            b_quotes[k].add(ln["name"])
            b_amt[k] += ln["net_amount"]
        fmt = {4: "#,##0.00"}
        r = write_summary(ws, 1, f"A. Quotations from {from_date} by team and month",
                          ["TEAM", "QUOTED MONTH", "Total number of quotes", "Total amount"],
                          [[k[0], k[1], v[0], v[1]] for k, v in sorted(a.items())], fmt)
        write_summary(ws, r, f"B. Quotations from {from_date} by team, month and brand",
                      ["TEAM", "QUOTED MONTH", "BRAND", "Total number of quotes", "Total amount of the brand"],
                      [[k[0], k[1], k[2], len(b_quotes[k]), b_amt[k]] for k in sorted(b_quotes)], {5: "#,##0.00"})
        for col, w in zip("ABCDE", (14, 14, 22, 22, 22)):
            ws.column_dimensions[col].width = w


def _plain(s):
    return re.sub(r"<[^>]+>", " ", s).strip() if isinstance(s, str) else s
