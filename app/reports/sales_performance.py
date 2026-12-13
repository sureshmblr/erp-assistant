"""Sales target & performance (from 'SALES target & performance- Analysis_v1').

Each submitted sales-invoice line gets a margin %, traced invoice -> sales order -> quotation:
  1. margin on the invoice line, else on the linked quotation line (same item),
  2. quote-specific overrides from config/report_rules.json win over everything,
  3. if the quote is older than the cut-off date (1 Apr 2026) and has no margin: half the average
     margin of the same sales person + brand on invoices from the cut-off date,
  4. if there is no linked quote: half the average margin of the same sales person + brand,
  5. SMART: shipping below 15% is treated as 13% and the difference moves the margin,
  6. Qatar: customs duty above 5% is capped at 5% and the difference is added to the margin.
Amounts are converted to USD at the configured rate and compared with uploaded targets.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from ..refdata import TeamRef, load_targets
from .base import FixedReport, ReportContext, ReportOutput, ReportParam
from .data import Rules, contains_any, f, fetch_doc_lines, fetch_sales_persons, month_key, norm, to_date
from .excel import Column, new_workbook, to_bytes, write_table_with_subtotals

MODES = ["MEA", "JC only", "India"]
USD_FMT, PCT_FMT = '"$"#,##0.00', '0.00'


def pm_code(pm: str) -> str:
    return pm.rsplit("-", 1)[-1].strip() if "-" in pm else pm.strip()


@dataclass
class SalesLine:
    invoice: str
    date: date | None
    company: str
    customer: str
    country: str
    sales_person: str
    ch: str
    team: str
    pm: str
    brand: str
    item_code: str
    qty: float
    net_rate: float
    net_amount: float
    margin_pct: float | None
    margin_source: str
    quotation: str
    usd: float

    @property
    def net_usd(self) -> float:
        return self.net_amount / self.usd

    @property
    def margin_usd(self) -> float:
        return self.net_usd * (self.margin_pct or 0) / 100


async def compute_sales_lines(ctx: ReportContext, mode: str, from_date: str, to_date_s: str,
                              warnings: list[str]) -> tuple[list[SalesLine], Rules, TeamRef]:
    rules = Rules.load()
    sr = rules.get("sales", {})
    usd = rules.usd
    teamref = TeamRef.load(ctx.storage.refdata_path("team_ref"))
    if not teamref.person_team:
        warnings.append("TEAM_REF has not been uploaded: team, CH and PM columns are blank and the JC brand "
                        "exclusion cannot be applied.")
    sim = ctx.field_map["sales_invoice"]
    dt = sim["doctype"]
    filters = [[dt, "docstatus", "=", 1], [dt, sim["fields"]["date"], ">=", from_date],
               [dt, sim["fields"]["date"], "<=", to_date_s]]
    rows = await fetch_doc_lines(ctx, "sales_invoice", filters, warnings)
    persons = await fetch_sales_persons(ctx, "sales_invoice", filters, warnings)

    # invoice line -> sales order line -> quotation
    so_names = sorted({r.get("i_sales_order") for r in rows if r.get("i_sales_order")})
    so_row_quote: dict[str, str] = {}
    so_quote: dict[str, str] = {}
    if so_names:
        sodt = ctx.field_map["sales_order"]["doctype"]
        for part in _chunks(so_names):
            for r in await fetch_doc_lines(ctx, "sales_order", [[sodt, "name", "in", part]], warnings,
                                           parent_keys=(), item_keys=("quotation", "item_code")):
                if r.get("i_quotation"):
                    so_row_quote[r.get("i_row") or ""] = r["i_quotation"]
                    so_quote.setdefault(r["name"], r["i_quotation"])
    quote_lines: dict[str, list[dict]] = defaultdict(list)
    quote_info: dict[str, dict] = {}
    qnames = sorted(set(so_row_quote.values()) | set(so_quote.values()))
    if qnames:
        qdt = ctx.field_map["quotation"]["doctype"]
        for part in _chunks(qnames):
            for r in await fetch_doc_lines(ctx, "quotation", [[qdt, "name", "in", part]], warnings,
                                           parent_keys=("date", "country"),
                                           item_keys=("part_number", "brand", "margin_pct", "shipping_pct",
                                                      "customs_pct")):
                quote_lines[r["name"]].append(r)
                quote_info[r["name"]] = r

    excl_comp = sr.get("exclude_companies", ["PVT. LTD", "Private Limited"])
    excl_pm = [c.upper() for c in sr.get("exclude_pm_codes", ["JC"])]
    lines: list[SalesLine] = []
    for r in rows:
        sp = persons.get(r["name"], "")
        brand = r.get("i_brand") or ""
        pm = teamref.pm_for(brand)
        is_india = contains_any(r.get("company"), excl_comp)
        if mode == "India" and not is_india:
            continue
        if mode != "India" and is_india:
            continue
        if contains_any(r.get("customer_name") or r.get("customer"), rules.get("exclude_customers", ["Avientek"])):
            continue
        if contains_any(sp, sr.get("exclude_sales_persons", ["Internal", "MANU"])):
            continue
        is_jc = pm_code(pm).upper() in excl_pm or norm(teamref.code_for(sp)).upper() in excl_pm
        if mode == "MEA" and is_jc:
            continue
        if mode == "JC only" and not is_jc:
            continue
        quote = so_row_quote.get(r.get("i_so_detail") or "") or so_quote.get(r.get("i_sales_order") or "", "")
        qline = _quote_line(quote_lines.get(quote, []), r.get("i_item_code"))
        margin, source = None, ""
        if r.get("i_margin_pct") not in (None, "", 0, 0.0):
            margin, source = f(r["i_margin_pct"]), "invoice"
        elif qline and qline.get("i_margin_pct") not in (None, "", 0, 0.0):
            margin, source = f(qline["i_margin_pct"]), "quotation"
        country = r.get("country") or (quote_info.get(quote) or {}).get("country") or ""
        lines.append(SalesLine(
            invoice=r["name"], date=to_date(r.get("date")), company=r.get("company") or "",
            customer=r.get("customer_name") or r.get("customer") or "", country=country, sales_person=sp,
            ch=teamref.code_for(sp), team=teamref.team_for(sp), pm=pm, brand=brand,
            item_code=r.get("i_item_code") or "", qty=f(r.get("i_qty")), net_rate=f(r.get("i_net_rate")),
            net_amount=f(r.get("i_net_amount")), margin_pct=margin, margin_source=source, quotation=quote, usd=usd))
        lines[-1]._q = qline  # type: ignore[attr-defined]
        lines[-1]._qdate = to_date((quote_info.get(quote) or {}).get("date"))  # type: ignore[attr-defined]

    cutoff = to_date(sr.get("low_margin_cutoff_date", "2026-04-01"))
    overrides = {norm(k): float(v) for k, v in sr.get("quote_margin_overrides", {}).items()}
    known_recent, known_all = defaultdict(list), defaultdict(list)
    for ln in lines:
        if ln.margin_pct is not None:
            key = (norm(ln.sales_person), norm(ln.brand))
            known_all[key].append(ln.margin_pct)
            if ln.date and cutoff and ln.date >= cutoff:
                known_recent[key].append(ln.margin_pct)

    def half_avg(pool, key):
        vals = pool.get(key) or []
        return (sum(vals) / len(vals)) / 2 if vals else None

    for ln in lines:
        key = (norm(ln.sales_person), norm(ln.brand))
        if norm(ln.quotation) in overrides:
            ln.margin_pct, ln.margin_source = overrides[norm(ln.quotation)], "override"
        elif ln.margin_pct is None:
            if not ln.quotation:
                ln.margin_pct, ln.margin_source = half_avg(known_all, key), "no quote: half avg"
            elif ln._qdate and cutoff and ln._qdate < cutoff:  # type: ignore[attr-defined]
                ln.margin_pct, ln.margin_source = half_avg(known_recent, key), "old quote: half avg"
            else:
                ln.margin_pct, ln.margin_source = 0.0, "no margin found"
            if ln.margin_pct is None:
                ln.margin_pct, ln.margin_source = 0.0, ln.margin_source + " (no history)"
        q = ln._q or {}  # type: ignore[attr-defined]
        ship = q.get("i_shipping_pct")
        if (norm(ln.brand) == norm(sr.get("smart_brand", "SMART")) and ln.date and cutoff and ln.date >= cutoff
                and ship not in (None, "") and f(ship) < float(sr.get("smart_shipping_floor_pct", 15))):
            ln.margin_pct += f(ship) - float(sr.get("smart_shipping_assumed_pct", 13))
            ln.margin_source += "; SMART shipping adj."
        customs = q.get("i_customs_pct")
        cap = float(sr.get("qatar_customs_cap_pct", 5))
        if norm(ln.country) == "qatar" and customs not in (None, "") and f(customs) > cap:
            ln.margin_pct += f(customs) - cap
            ln.margin_source += "; Qatar customs adj."
    return lines, rules, teamref


def _quote_line(qlines: list[dict], item_code) -> dict | None:
    for q in qlines:
        if q.get("i_part_number") == item_code:
            return q
    return qlines[0] if qlines else None


def _chunks(seq, n=300):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def months_between(from_date: str, to_date_s: str) -> set[int]:
    a, b = to_date(from_date), to_date(to_date_s)
    if not a or not b:
        return set(range(1, 13))
    if a.year != b.year:
        return set(range(1, 13))
    return set(range(a.month, b.month + 1))


class SalesPerformanceReport(FixedReport):
    id = "sales_performance"
    title = "Sales target & performance"
    description = ("Invoices with margin traced to the quotation (with the agreed fallbacks and adjustments), "
                   "in USD, by team, CH, PM and brand against uploaded targets, plus a monthly view.")
    allowed_roles = {"Sales Manager", "Accounts Manager"}

    def __init__(self):
        self.params = [
            ReportParam("mode", "Scope", "select", "MEA", options=MODES,
                        help="MEA excludes India companies and JC; 'JC only' is report 2; India is PVT. LTD only."),
            ReportParam("from_date", "Invoices from", "date", None, help="Default from report_rules.json"),
            ReportParam("to_date", "Invoices to", "date", None, help="Default today"),
        ]

    async def run(self, ctx: ReportContext) -> ReportOutput:
        warnings: list[str] = []
        rules_raw = Rules.load().get("sales", {})
        mode = ctx.params.get("mode") or "MEA"
        from_date = ctx.params.get("from_date") or rules_raw.get("from_date", "2026-01-01")
        to_date_s = ctx.params.get("to_date") or date.today().isoformat()
        lines, rules, teamref = await compute_sales_lines(ctx, mode, from_date, to_date_s, warnings)
        targets = load_targets(ctx.storage.refdata_path("targets"))
        if not targets:
            warnings.append("Targets (PM_CH_REF_DATA) have not been uploaded, so target columns are empty.")
        months = months_between(from_date, to_date_s)
        targets = [t for t in targets if t["month"] in months]

        wb = new_workbook()
        detail = [{
            "date": ln.date, "invoice": ln.invoice, "company": ln.company, "customer": ln.customer,
            "country": ln.country, "team": ln.team, "sp": ln.sales_person, "ch": ln.ch, "pm": ln.pm,
            "brand": ln.brand, "item": ln.item_code, "qty": ln.qty, "rate_usd": round(ln.net_rate / ln.usd, 4),
            "net": ln.net_amount, "net_usd": round(ln.net_usd, 2), "margin_pct": round(ln.margin_pct or 0, 2),
            "margin_usd": round(ln.margin_usd, 2), "source": ln.margin_source, "quote": ln.quotation,
        } for ln in lines]
        cols = [Column("Posting Date", "date", 11, "yyyy-mm-dd"), Column("Sales Invoice", "invoice", 18),
                Column("Company", "company", 18), Column("Customer Name", "customer", 24),
                Column("Country", "country", 10), Column("TEAM", "team", 9), Column("Sales Person", "sp", 16),
                Column("CH", "ch", 6), Column("PM", "pm", 14), Column("Brand", "brand", 12),
                Column("Item", "item", 14), Column("Qty", "qty", 7, "#,##0.##", subtotal=True),
                Column("Sales_Unit_Rate_USD", "rate_usd", 11, USD_FMT),
                Column("Net Amount (Company Currency)", "net", 13, "#,##0.00", subtotal=True),
                Column("Net_Amount_USD", "net_usd", 13, USD_FMT, subtotal=True),
                Column("Margin %", "margin_pct", 9, PCT_FMT),
                Column("Margin Value USD", "margin_usd", 13, USD_FMT, subtotal=True),
                Column("Margin source", "source", 22), Column("_Linked_Quote_Ref", "quote", 18)]
        ws = write_table_with_subtotals(wb, "Sales_Invoice_With_Margin", cols, detail,
                                        note=f"{mode} invoices {from_date} to {to_date_s}")
        keys = [c.key for c in cols]
        n, m, p = (ws.cell(row=2, column=keys.index(k) + 1).column_letter for k in ("net_usd", "margin_usd", "margin_pct"))
        ws[f"{p}2"] = f"=IFERROR({m}2/{n}2*100,0)"
        ws[f"{p}2"].number_format = PCT_FMT

        def tkey(t, dims):
            return tuple(norm(t[d]) for d in dims)

        def group_sheet(title, dims, labels, line_key, target_dims=None):
            agg = defaultdict(lambda: [0.0, 0.0])
            for ln in lines:
                k = line_key(ln)
                agg[k][0] += ln.net_usd
                agg[k][1] += ln.margin_usd
            tsum = defaultdict(lambda: [0.0, 0.0])
            if target_dims:
                for t in targets:
                    tk = tkey(t, target_dims)
                    tsum[tk][0] += t["target"]
                    tsum[tk][1] += t["margin"]
            rows = []
            for k in sorted(agg, key=lambda x: tuple(str(v) for v in x)):
                net, mar = agg[k]
                tk = tuple(norm(v) for v in k[-len(target_dims):]) if target_dims else ()
                tr, tm = tsum.get(tk, [0.0, 0.0]) if target_dims else (0.0, 0.0)
                row = {f"k{i}": v for i, v in enumerate(k)}
                row.update(net=round(net, 2), margin=round(mar, 2), pct=round(mar / net * 100, 2) if net else 0,
                           target=round(tr, 2) or None, tmargin=round(tm, 2) or None,
                           ach=round(net / tr * 100, 1) if tr else None,
                           mach=round(mar / tm * 100, 1) if tm else None)
                rows.append(row)
            c = [Column(lbl, f"k{i}", 16) for i, lbl in enumerate(labels)] + [
                Column("Net_Amount_USD", "net", 14, USD_FMT, subtotal=True),
                Column("Margin USD", "margin", 13, USD_FMT, subtotal=True), Column("Margin %", "pct", 9, PCT_FMT),
                Column("Target Revenue USD", "target", 14, USD_FMT, subtotal=True),
                Column("Target Margin USD", "tmargin", 14, USD_FMT, subtotal=True),
                Column("% Revenue achievement", "ach", 11, "0.0"), Column("% Margin achievement", "mach", 11, "0.0")]
            write_table_with_subtotals(wb, title, c, rows)

        group_sheet("BY_TEAM", ["team"], ["TEAM"], lambda ln: (ln.team or "(no team)",), ["team"])
        group_sheet("BY_SALESPERSON", ["sp"], ["Sales Person", "CH"], lambda ln: (ln.sales_person, ln.ch), ["ch"])
        group_sheet("BY_BRAND", ["brand"], ["PM", "Brand"], lambda ln: (ln.pm, ln.brand), ["brand"])
        group_sheet("BY_PM", ["pm"], ["PM"], lambda ln: (pm_code(ln.pm),), ["pm"])
        group_sheet("BY_PM_BRAND_SP_TEAM", [], ["PM", "Brand", "Sales Person", "TEAM"],
                    lambda ln: (pm_code(ln.pm), ln.brand, ln.sales_person, ln.team), None)
        # Monthly view
        mon = defaultdict(lambda: [0.0, 0.0])
        for ln in lines:
            k = (month_key(ln.date), ln.team or "(no team)")
            mon[k][0] += ln.net_usd
            mon[k][1] += ln.margin_usd
        write_table_with_subtotals(wb, "MONTHLY", [
            Column("Month", "month", 10), Column("TEAM", "team", 10),
            Column("Net_Amount_USD", "net", 14, USD_FMT, subtotal=True),
            Column("Margin USD", "margin", 13, USD_FMT, subtotal=True), Column("Margin %", "pct", 9, PCT_FMT)],
            [{"month": k[0], "team": k[1], "net": round(v[0], 2), "margin": round(v[1], 2),
              "pct": round(v[1] / v[0] * 100, 2) if v[0] else 0} for k, v in sorted(mon.items())])
        if warnings:
            ws = wb.create_sheet("Notes")
            for i, w in enumerate(warnings, 1):
                ws.cell(row=i, column=1, value=w)

        net = sum(ln.net_usd for ln in lines)
        mar = sum(ln.margin_usd for ln in lines)
        tgt = sum(t["target"] for t in targets)
        fallback = sum(1 for ln in lines if "avg" in ln.margin_source or "no margin" in ln.margin_source)
        summary = (f"{mode} invoices {from_date} to {to_date_s}: {len(lines)} lines, net USD {net:,.2f}, "
                   f"margin USD {mar:,.2f} ({(mar / net * 100) if net else 0:.2f}%)"
                   + (f", {net / tgt * 100:.1f}% of target USD {tgt:,.2f}" if tgt else "")
                   + f". {fallback} lines used a fallback margin.")
        return ReportOutput(f"Sales_Performance_{mode.replace(' ', '_')}_{date.today().isoformat()}.xlsx",
                            to_bytes(wb), summary, warnings)
