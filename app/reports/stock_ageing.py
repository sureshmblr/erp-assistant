"""Stock ageing & free stock (from 'STOCK REPORT- aging and free stock analysis' and
'TEAM_AGING_STOCK REPORT').

Ageing uses batch manufacturing dates, in monthly buckets up to > 1 year. Reserved stock is the
undelivered quantity on open sales orders (status 'To Deliver and Bill'), spread over the buckets
oldest first. Free stock = warehouse stock - reserved. Values are in USD using
unit price = (stock value / stock qty) / USD rate.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from ..refdata import TeamRef
from .base import FixedReport, ReportContext, ReportOutput, ReportParam
from .data import (BUCKETS, Rules, load_ageing, load_items, load_open_purchase_orders,
                   load_open_sales_orders, load_stock, norm, reserve_oldest_first)
from .excel import Column, new_workbook, to_bytes, write_table_with_subtotals

TYPES = ("Warehouse Stock", "Reserved stock", "Free Stock", "Ordered Stock")
QTY_FMT, VAL_FMT = "#,##0.##", '"$"#,##0.00'


def bucket_columns() -> list[Column]:
    cols = []
    for i, b in enumerate(BUCKETS):
        cols.append(Column(f"{b}- Qty", f"q{i}", 9, QTY_FMT, subtotal=True))
        cols.append(Column(f"{b}- Value", f"v{i}", 11, VAL_FMT, subtotal=True))
    cols += [Column("Total Qty", "total_qty", 10, QTY_FMT, subtotal=True),
             Column("Total Value (USD)", "total_value", 13, VAL_FMT, subtotal=True),
             Column("Unit price (USD)", "unit_price", 11, VAL_FMT),
             Column("Backorder", "backorder", 10, QTY_FMT, subtotal=True)]
    return cols


def head_columns(*extra: tuple[str, str, int]) -> list[Column]:
    cols = [Column("Product Manager", "pm", 15), Column("Type", "type", 15)]
    cols += [Column(h, k, w) for h, k, w in extra]
    cols += [Column("Brand", "brand", 14), Column("Item code", "item_code", 18), Column("Part Number", "part", 18),
             Column("Item name", "item_name", 24), Column("Description", "description", 34)]
    return cols


def four_rows(base: dict, stock_vec: list[float], reserved: float, ordered: float, unit: float,
              include: tuple[str, ...] = TYPES) -> list[dict]:
    res_vec = reserve_oldest_first(stock_vec, reserved)
    free_vec = [s - r for s, r in zip(stock_vec, res_vec)]
    backorder = max(reserved - sum(stock_vec), 0.0)
    rows = []
    for t, vec in (("Warehouse Stock", stock_vec), ("Reserved stock", res_vec), ("Free Stock", free_vec)):
        if t not in include:
            continue
        row = dict(base, type=t, unit_price=round(unit, 4))
        for i, q in enumerate(vec):
            row[f"q{i}"] = q or None
            row[f"v{i}"] = round(q * unit, 2) or None
        row["total_qty"] = sum(vec)
        row["total_value"] = round(sum(vec) * unit, 2)
        if t == "Reserved stock":
            row["backorder"] = backorder or None
        rows.append(row)
    if "Ordered Stock" in include:
        rows.append(dict(base, type="Ordered Stock", unit_price=round(unit, 4), total_qty=ordered or None,
                         total_value=round(ordered * unit, 2) or None))
    return rows


class StockAgeingReport(FixedReport):
    id = "stock_ageing"
    title = "Stock ageing & free stock"
    description = ("Batch ageing in monthly buckets with reserved, free and ordered stock and USD values: "
                   "combined, by company, by team and by warehouse, plus reserved, free-stock and brand sheets.")
    allowed_roles = {"Stock User", "Stock Manager", "Sales Manager", "Purchase Manager"}

    def __init__(self):
        self.params = [ReportParam("region", "Region", "select", "MEA", options=["MEA", "India"])]

    async def run(self, ctx: ReportContext) -> ReportOutput:
        region = ctx.params.get("region") or "MEA"
        rules, warnings = Rules.load(), []
        usd = rules.usd
        teamref = TeamRef.load(ctx.storage.refdata_path("team_ref"))
        if not teamref.person_team:
            warnings.append("TEAM_REF has not been uploaded: Product Manager and team columns are blank.")
        stock = await load_stock(ctx, rules, region, warnings)
        ageing = await load_ageing(ctx, stock, warnings)
        so_lines = [ln for ln in await load_open_sales_orders(ctx, rules, region, teamref, warnings)
                    if "draft" not in norm(ln.status)]
        pos = await load_open_purchase_orders(ctx, rules, region, warnings)
        codes = {i for i, _ in stock.qty} | {ln.item_code for ln in so_lines} | {p.item_code for p in pos}
        items = await load_items(ctx, codes, warnings)

        def base(code, **kw):
            it = items[code]
            return dict(pm=teamref.pm_for(it.brand), brand=it.brand, item_code=code, part=it.part_number,
                        item_name=it.item_name, description=it.description, **kw)

        n = len(BUCKETS)
        vec_item = defaultdict(lambda: [0.0] * n)
        vec_company = defaultdict(lambda: [0.0] * n)
        vec_team = defaultdict(lambda: [0.0] * n)
        for (code, wh), vec in ageing.items():
            company = stock.warehouses.get(wh, "")
            team = teamref.warehouse_team.get(norm(wh), "") or "(no team)"
            for i, q in enumerate(vec):
                vec_item[code][i] += q
                vec_company[(company, code)][i] += q
                vec_team[(team, code)][i] += q
        res_item, res_company, res_team = defaultdict(float), defaultdict(float), defaultdict(float)
        so_qty, so_deliv = defaultdict(float), defaultdict(float)
        for ln in so_lines:
            res_item[ln.item_code] += ln.yet_to_deliver
            res_company[(ln.company, ln.item_code)] += ln.yet_to_deliver
            res_team[(ln.team or "(no team)", ln.item_code)] += ln.yet_to_deliver
            so_qty[ln.item_code] += ln.qty
            so_deliv[ln.item_code] += ln.delivered
        ord_item, ord_company = defaultdict(float), defaultdict(float)
        for p in pos:
            ord_item[p.item_code] += p.to_receive
            ord_company[(p.company, p.item_code)] += p.to_receive

        unit = {c: stock.unit_price_usd(c, usd) for c in codes}
        wb = new_workbook()
        bc = bucket_columns()

        # 1. Combined
        rows = []
        for code in sorted(codes, key=lambda c: (items[c].brand, c)):
            rows += four_rows(base(code, company="All", warehouse="All"), vec_item[code], res_item[code],
                              ord_item[code], unit[code])
        write_table_with_subtotals(wb, "Stock Report", head_columns(("Company", "company", 14),
                                   ("Warehouse", "warehouse", 14)) + bc, rows, usd_rate=None,
                                   note=f"{region} combined ageing. Filter 'Type' to see subtotals per type.")
        # 2. Company
        rows = []
        for key in sorted(set(vec_company) | set(res_company) | set(ord_company)):
            company, code = key
            up = stock.unit_price_usd(code, usd, company) or unit[code]
            rows += four_rows(base(code, company=company, warehouse="All"), vec_company[key],
                              res_company[key], ord_company[key], up)
        write_table_with_subtotals(wb, "Company Ageing", head_columns(("Company", "company", 22),
                                   ("Warehouse", "warehouse", 10)) + bc, rows,
                                   note="Reserved stock is matched to the sales order's company.")
        # 3. Team
        rows = []
        for key in sorted(set(vec_team) | set(res_team)):
            team, code = key
            rows += four_rows(base(code, team=team), vec_team[key], res_team[key], 0.0, unit[code],
                              include=TYPES[:3])
        write_table_with_subtotals(wb, "Team Ageing", head_columns(("TEAM", "team", 12)) + bc, rows,
                                   note="Stock team comes from TEAM_REF warehouse groups; reserved from the "
                                        "sales order's team (sales person).")
        # 4. Warehouse
        rows = []
        for (code, wh), vec in sorted(ageing.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            rows += four_rows(base(code, company=stock.warehouses.get(wh, ""), warehouse=wh), vec, 0.0, 0.0,
                              unit[code], include=("Warehouse Stock",))
        write_table_with_subtotals(wb, "Warehouse Ageing", head_columns(("Company", "company", 18),
                                   ("Warehouse", "warehouse", 22)) + bc, rows)
        # 5. Reserved qty
        rows = [dict(base(c), so_qty=so_qty[c], delivered=so_deliv[c], res=res_item[c])
                for c in sorted(res_item)]
        write_table_with_subtotals(wb, "Reserved Qty", [
            Column("Brand", "brand", 14), Column("Item code", "item_code", 18), Column("Part Number", "part", 18),
            Column("Description", "description", 34),
            Column("Quantity (Sales Order Item)", "so_qty", 12, QTY_FMT, subtotal=True),
            Column("Delivered Qty (Sales Order Item)", "delivered", 12, QTY_FMT, subtotal=True),
            Column("RES_Qty", "res", 10, QTY_FMT, subtotal=True)], rows)
        # 6. WH free stock
        rows = []
        for c in sorted(codes, key=lambda c: (items[c].brand, c)):
            bal, res = sum(vec_item[c]), res_item[c]
            free = bal - res
            rows.append(dict(base(c), balance=bal, res=res, free=free, backorder=max(res - bal, 0) or None,
                             unit=round(unit[c], 4), ttl_bal=round(bal * unit[c], 2),
                             ttl_res=round(res * unit[c], 2), ttl_free=round(free * unit[c], 2)))
        write_table_with_subtotals(wb, "WH_FREE_Stock", [
            Column("Brand", "brand", 14), Column("Item code", "item_code", 18), Column("Part Number", "part", 18),
            Column("Description", "description", 34), Column("Balance", "balance", 10, QTY_FMT, subtotal=True),
            Column("RES_Qty", "res", 10, QTY_FMT, subtotal=True), Column("Free_Stock", "free", 10, QTY_FMT, subtotal=True),
            Column("Backorder", "backorder", 10, QTY_FMT, subtotal=True), Column("Unit_price", "unit", 10, VAL_FMT),
            Column("TTL_Balance", "ttl_bal", 12, VAL_FMT, subtotal=True),
            Column("TTL_RES_qty", "ttl_res", 12, VAL_FMT, subtotal=True),
            Column("TTL_free_stock", "ttl_free", 12, VAL_FMT, subtotal=True)], rows,
            note="Free stock can be negative when reservations exceed stock (see Backorder).")
        # 7. Brand ageing value (free stock)
        brand_vals = defaultdict(lambda: [0.0] * n)
        for c in codes:
            free_vec = [s - r for s, r in zip(vec_item[c], reserve_oldest_first(vec_item[c], res_item[c]))]
            for i, q in enumerate(free_vec):
                brand_vals[items[c].brand or "(no brand)"][i] += q * unit[c]
        rows = [dict(brand=b, **{f"v{i}": round(v, 2) for i, v in enumerate(vec)}, total=round(sum(vec), 2))
                for b, vec in sorted(brand_vals.items())]
        write_table_with_subtotals(wb, "Brand Ageing Value", [Column("Brand", "brand", 18)] +
                                   [Column(f"{b} (USD)", f"v{i}", 11, VAL_FMT, subtotal=True) for i, b in enumerate(BUCKETS)] +
                                   [Column("Total free stock value (USD)", "total", 14, VAL_FMT, subtotal=True)], rows)
        if warnings:
            ws = wb.create_sheet("Notes")
            for i, w in enumerate(warnings, 1):
                ws.cell(row=i, column=1, value=w)

        total_bal = sum(sum(v) for v in vec_item.values())
        total_res = sum(res_item.values())
        total_val = sum(sum(vec_item[c]) * unit[c] for c in codes)
        free_val = sum(r["ttl_free"] for r in [dict(ttl_free=(sum(vec_item[c]) - res_item[c]) * unit[c]) for c in codes])
        old = sum(v[12] * unit[c] for c, v in vec_item.items())
        summary = (f"{region}: {len(codes)} items, stock {total_bal:,.0f} units worth USD {total_val:,.2f}; "
                   f"reserved {total_res:,.0f} units; free stock value USD {free_val:,.2f}; "
                   f"stock older than 1 year USD {old:,.2f}.")
        return ReportOutput(f"Stock_Ageing_{region}_{date.today().isoformat()}.xlsx", to_bytes(wb), summary, warnings)
