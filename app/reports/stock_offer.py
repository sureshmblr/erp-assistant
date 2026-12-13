"""Free-stock offer to customers (from 'STOCK_report_to_customer').

Free stock per warehouse is what is left after the MEA allocation of open sales orders. Brands are
mapped to the seven offer categories with the SHRSTCK contact list (sheet Index, Category L1-L3).
Recipients per category come from 'Data to share stock' (marked 'x'); contacts with the same
permissions are grouped into one BCC list. Read-only: no e-mails are created or sent.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from ..refdata import load_stock_contacts
from .allocation import compute_allocation
from .base import FixedReport, ReportContext, ReportOutput
from .data import load_items, norm
from .excel import Column, new_workbook, to_bytes, write_table_with_subtotals


class StockOfferReport(FixedReport):
    id = "stock_offer"
    title = "Free stock offer to customers"
    description = ("MEA free stock (after allocating open orders) by the seven offer categories, plus BCC "
                   "recipient lists from the stock-share contact list. No e-mails are sent.")
    allowed_roles = {"Sales Manager", "Stock Manager"}
    params = []

    async def run(self, ctx: ReportContext) -> ReportOutput:
        warnings: list[str] = []
        rules, teamref, stock, lines, open_pos, allocs, leftover = await compute_allocation(ctx, "MEA", warnings)
        brand_cats, contacts = load_stock_contacts(ctx.storage.refdata_path("stock_contacts"))
        if not brand_cats:
            warnings.append("The stock-share contact list has not been uploaded, so brands cannot be mapped to "
                            "categories and there are no recipients.")
        categories = rules.get("stock_offer_categories", [])
        free = {k: q for k, q in leftover.items() if q > 0}
        items = await load_items(ctx, {i for i, _ in free}, warnings)

        wb = new_workbook()
        cols = [Column("Part number", "part", 18), Column("Item name", "item_name", 26),
                Column("Description", "description", 40), Column("Brand", "brand", 14),
                Column("Warehouse location", "warehouse", 24), Column("Free qty", "qty", 10, "#,##0.##", subtotal=True)]
        counts = {}
        for cat in categories:
            rows = []
            for (code, wh), q in sorted(free.items(), key=lambda kv: (items[kv[0][0]].brand, kv[0][0], kv[0][1])):
                it = items[code]
                if cat in brand_cats.get(norm(it.brand), set()):
                    rows.append({"part": it.part_number, "item_name": it.item_name, "description": it.description,
                                 "brand": it.brand, "warehouse": wh, "qty": q})
            counts[cat] = len(rows)
            write_table_with_subtotals(wb, cat[:31], cols, rows, note=f"Free stock: {cat} ({date.today():%d %b %Y})")

        # Recipients
        rec_rows = []
        for cat in categories:
            emails = sorted({c["email"] for c in contacts if cat in c["categories"]}, key=str.lower)
            rec_rows.append({"category": cat, "count": len(emails), "bcc": "; ".join(emails)})
        write_table_with_subtotals(wb, "Recipients by category", [
            Column("Category", "category", 30), Column("Contacts", "count", 10, subtotal=True),
            Column("BCC (copy into the mail)", "bcc", 100)], rec_rows)
        groups = defaultdict(list)
        for c in contacts:
            if c["categories"]:
                groups[tuple(sorted(c["categories"]))].append(c)
        grp_rows = []
        for i, (cats, members) in enumerate(sorted(groups.items(), key=lambda kv: (-len(kv[0]), kv[0])), 1):
            grp_rows.append({"group": f"Mail {i}", "cats": ", ".join(cats), "count": len(members),
                             "attach": ", ".join(c for c in categories if c in cats),
                             "bcc": "; ".join(sorted({m["email"] for m in members}, key=str.lower))})
        write_table_with_subtotals(wb, "Mail groups (BCC)", [
            Column("Mail", "group", 9), Column("Categories (sheets to attach)", "attach", 50),
            Column("Contacts", "count", 9, subtotal=True), Column("BCC only", "bcc", 100)], grp_rows,
            note="Contacts with the same permissions share one mail. Always put recipients in BCC. "
                 "This app does not create or send e-mails.")
        if warnings:
            ws = wb.create_sheet("Notes")
            for i, w in enumerate(warnings, 1):
                ws.cell(row=i, column=1, value=w)
        summary = (f"Free stock lines per category: " + ", ".join(f"{c}: {n}" for c, n in counts.items())
                   + f". {len(contacts)} contacts in {len(grp_rows)} BCC mail groups.")
        return ReportOutput(f"Stock_Offer_MEA_{date.today().isoformat()}.xlsx", to_bytes(wb), summary, warnings)
