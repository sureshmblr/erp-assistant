"""Shared data loading and business rules for the fixed reports.

All loaders read through the ERP adapter with the signed-in user's session, so a user only
ever gets the rows ERPNext lets them read. Field names come from config/field_map.json and
are checked against the live doctypes; missing ones are reported as warnings.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

from ..config import load_json_config
from ..refdata import TeamRef
from .base import ReportContext

STANDARD_FIELDS = {"name", "docstatus", "creation", "modified", "owner", "parent", "idx"}


# ----------------------------------------------------------------------------- rules
def norm(s: Any) -> str:
    return " ".join(str(s or "").split()).lower()


def contains_any(value: Any, needles: Iterable[str]) -> bool:
    v = norm(value)
    return any(norm(n) and norm(n) in v for n in needles)


@dataclass
class Rules:
    raw: dict

    @classmethod
    def load(cls) -> "Rules":
        return cls(load_json_config("report_rules.json"))

    def get(self, key, default=None):
        return self.raw.get(key, default)

    @property
    def usd(self) -> float:
        return float(self.raw.get("usd_rate", 3.67))

    def company_in_region(self, company: str, region: str) -> bool:
        india = self.raw.get("india_companies", [])
        if region == "India":
            return contains_any(company, india)
        return not contains_any(company, self.raw.get("exclude_companies_mea", []))

    def warehouse_ok(self, warehouse: str, region: str) -> bool:
        key = "exclude_warehouses_india" if region == "India" else "exclude_warehouses"
        return not contains_any(warehouse, self.raw.get(key, []))


# ----------------------------------------------------------------------------- field mapping
async def existing_fields(ctx: ReportContext, doctype: str, mapping: dict, warnings: list[str]) -> dict:
    """Keep only mapped fields that exist on the doctype (custom fields are often guesses)."""
    cache = ctx.params.setdefault("_meta_cache", {})
    if doctype not in cache:
        try:
            meta = await ctx.adapter.describe(ctx.erp, doctype)
            cache[doctype] = {f["name"] for f in meta["fields"]} | STANDARD_FIELDS
        except Exception:  # noqa: BLE001 - meta not readable: trust the map
            cache[doctype] = None
    names = cache[doctype]
    out = {}
    for k, v in mapping.items():
        if not v:
            continue
        if names is None or v in names:
            out[k] = v
        else:
            msg = f"Field '{v}' ({k}) not found on {doctype}; treated as blank. Update config/field_map.json."
            if msg not in warnings:
                warnings.append(msg)
    return out


async def fetch_doc_lines(ctx: ReportContext, section: str, filters: list, warnings: list[str],
                          with_items: bool = True, parent_keys: Iterable[str] | None = None,
                          item_keys: Iterable[str] | None = None) -> list[dict]:
    """One row per document line: parent keys as-is, item keys prefixed with 'i_'."""
    fm = ctx.field_map[section]
    dt = fm["doctype"]
    pmap = {k: v for k, v in fm["fields"].items() if parent_keys is None or k in parent_keys}
    pf = await existing_fields(ctx, dt, pmap, warnings)
    fields = ["name", "docstatus"] + [f"`tab{dt}`.{v} as {k}" for k, v in pf.items()]
    if with_items:
        it = fm["item_table"]
        imap = {k: v for k, v in fm["item_fields"].items() if item_keys is None or k in item_keys}
        itf = await existing_fields(ctx, it, imap, warnings)
        fields += [f"`tab{it}`.name as i_row"] + [f"`tab{it}`.{v} as i_{k}" for k, v in itf.items()]
    return await ctx.adapter.list_all(ctx.erp, dt, fields=fields, filters=filters,
                                      order_by=f"`tab{dt}`.name asc")


async def fetch_sales_persons(ctx: ReportContext, section: str, filters: list, warnings: list[str]) -> dict[str, str]:
    """Document name -> main sales person (highest allocation)."""
    fm = ctx.field_map[section]
    dt, tdt = fm["doctype"], fm.get("sales_team_table")
    if not tdt:
        return {}
    tf = await existing_fields(ctx, tdt, fm["sales_team_fields"], warnings)
    if "sales_person" not in tf:
        return {}
    fields = ["name", f"`tab{tdt}`.{tf['sales_person']} as sp"]
    if "allocated_percentage" in tf:
        fields.append(f"`tab{tdt}`.{tf['allocated_percentage']} as pct")
    best: dict[str, float] = {}
    out: dict[str, str] = {}
    for r in await ctx.adapter.list_all(ctx.erp, dt, fields=fields, filters=filters):
        sp, pct = r.get("sp"), float(r.get("pct") or 0)
        if sp and (r["name"] not in best or pct > best[r["name"]]):
            best[r["name"]], out[r["name"]] = pct, sp
    return out


def chunks(seq: list, n: int = 400):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def to_date(v) -> date | None:
    if not v:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def month_key(v) -> str:
    d = to_date(v)
    return d.strftime("%Y-%m") if d else ""


def plain(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip() if isinstance(s, str) else s


def f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# ----------------------------------------------------------------------------- master data
@dataclass
class ItemInfo:
    item_code: str
    item_name: str = ""
    description: str = ""
    brand: str = ""
    part_number: str = ""


async def load_items(ctx: ReportContext, codes: Iterable[str], warnings: list[str]) -> dict[str, ItemInfo]:
    codes = sorted({c for c in codes if c})
    fm = ctx.field_map["item"]
    ff = await existing_fields(ctx, fm["doctype"], fm["fields"], warnings)
    fields = ["name"] + [f"{v} as {k}" for k, v in ff.items() if k != "item_code"]
    out: dict[str, ItemInfo] = {}
    for part in chunks(codes):
        for r in await ctx.adapter.list_all(ctx.erp, fm["doctype"], fields=fields, filters=[["name", "in", part]]):
            out[r["name"]] = ItemInfo(r["name"], r.get("item_name") or "", plain(r.get("description")) or "",
                                      r.get("brand") or "", r.get("part_number") or r["name"])
    for c in codes:
        out.setdefault(c, ItemInfo(c, part_number=c))
    return out


@dataclass
class StockData:
    warehouses: dict[str, str]                      # included warehouse -> company
    qty: dict[tuple[str, str], float]               # (item, warehouse) -> qty
    value: dict[tuple[str, str], float]             # (item, warehouse) -> stock value (company currency)

    def _index(self) -> dict[str, list[str]]:
        idx = getattr(self, "_by_item", None)
        if idx is None:
            idx = defaultdict(list)
            for (i, w) in self.qty:
                idx[i].append(w)
            self._by_item = idx
        return idx

    def item_qty(self, item: str) -> float:
        return sum(self.qty[(item, w)] for w in self._index().get(item, []))

    def unit_price_usd(self, item: str, usd: float, company: str | None = None) -> float:
        q = v = 0.0
        for w in self._index().get(item, []):
            if company is None or self.warehouses.get(w) == company:
                q += self.qty[(item, w)]
                v += self.value.get((item, w), 0.0)
        return (v / q) / usd if q > 0 else 0.0


async def load_stock(ctx: ReportContext, rules: Rules, region: str, warnings: list[str]) -> StockData:
    wm = ctx.field_map["warehouse"]
    wf = await existing_fields(ctx, wm["doctype"], wm["fields"], warnings)
    fields = ["name"] + [f"{v} as {k}" for k, v in wf.items()]
    warehouses = {}
    for w in await ctx.adapter.list_all(ctx.erp, wm["doctype"], fields=fields):
        if w.get("is_group") or w.get("disabled"):
            continue
        if rules.company_in_region(w.get("company", ""), region) and rules.warehouse_ok(w["name"], region):
            warehouses[w["name"]] = w.get("company", "")
    bm = ctx.field_map["bin"]
    bf = await existing_fields(ctx, bm["doctype"], bm["fields"], warnings)
    fields = [f"{v} as {k}" for k, v in bf.items()]
    qty, value = {}, {}
    for b in await ctx.adapter.list_all(ctx.erp, bm["doctype"], fields=fields,
                                        filters=[[bf.get("actual_qty", "actual_qty"), "!=", 0]]):
        if b.get("warehouse") in warehouses and f(b.get("actual_qty")) > 0:
            key = (b["item_code"], b["warehouse"])
            qty[key] = qty.get(key, 0) + f(b.get("actual_qty"))
            value[key] = value.get(key, 0) + f(b.get("stock_value"))
    return StockData(warehouses, qty, value)


# ----------------------------------------------------------------------------- sales / purchase orders
@dataclass
class SOLine:
    so: str
    row: str
    status: str
    date: date | None
    submitted: str            # sortable submission timestamp (falls back to date)
    company: str
    customer: str
    customer_name: str
    customer_po: str
    item_code: str
    brand: str
    qty: float
    delivered: float
    net_rate: float
    delivery_date: Any
    eta_history: str
    quotation: str
    sales_person: str = ""
    team: str = ""
    pm: str = ""

    @property
    def yet_to_deliver(self) -> float:
        return max(self.qty - self.delivered, 0.0)


async def load_open_sales_orders(ctx: ReportContext, rules: Rules, region: str, teamref: TeamRef,
                                 warnings: list[str]) -> list[SOLine]:
    fm = ctx.field_map["sales_order"]
    dt = fm["doctype"]
    statuses = rules.get("open_so_statuses", ["To Deliver and Bill", "Draft"])
    filters = [[dt, "docstatus", "!=", 2], [dt, "status", "in", statuses]]
    rows = await fetch_doc_lines(ctx, "sales_order", filters, warnings)
    persons = await fetch_sales_persons(ctx, "sales_order", filters, warnings)
    out = []
    for r in rows:
        sp = persons.get(r["name"], "")
        if not rules.company_in_region(r.get("company", ""), region):
            continue
        if contains_any(r.get("customer_name") or r.get("customer"), rules.get("exclude_customers", [])):
            continue
        if contains_any(sp, rules.get("exclude_sales_persons", [])):
            continue
        sub = r.get("submission_datetime") or r.get("date") or ""
        line = SOLine(
            so=r["name"], row=r.get("i_row") or "", status=r.get("status") or "", date=to_date(r.get("date")),
            submitted=str(sub), company=r.get("company") or "", customer=r.get("customer") or "",
            customer_name=r.get("customer_name") or "", customer_po=r.get("customer_po") or "",
            item_code=r.get("i_item_code") or "", brand=r.get("i_brand") or "", qty=f(r.get("i_qty")),
            delivered=f(r.get("i_delivered_qty")), net_rate=f(r.get("i_net_rate")),
            delivery_date=to_date(r.get("i_delivery_date")), eta_history=plain(r.get("i_eta_history")) or "",
            quotation=r.get("i_quotation") or "", sales_person=sp, team=teamref.team_for(sp),
            pm=teamref.pm_for(r.get("i_brand")),
        )
        if line.item_code and line.yet_to_deliver > 0:
            out.append(line)
    return out


@dataclass
class POLine:
    po: str
    date: date | None
    status: str
    supplier: str
    supplier_name: str
    company: str
    internal: bool
    item_code: str
    qty: float
    received: float
    sales_order: str

    @property
    def to_receive(self) -> float:
        return max(self.qty - self.received, 0.0)


async def load_open_purchase_orders(ctx: ReportContext, rules: Rules, region: str | None,
                                    warnings: list[str], all_statuses: bool = False) -> list[POLine]:
    fm = ctx.field_map["purchase_order"]
    dt = fm["doctype"]
    filters = [[dt, "docstatus", "=", 1]]
    if not all_statuses:
        filters.append([dt, "status", "in", rules.get("open_po_statuses", ["To Receive and Bill"])])
    out = []
    for r in await fetch_doc_lines(ctx, "purchase_order", filters, warnings):
        if region and not rules.company_in_region(r.get("company", ""), region):
            continue
        if not all_statuses and contains_any(r.get("supplier_name") or r.get("supplier"),
                                             rules.get("exclude_suppliers", [])):
            continue
        out.append(POLine(r["name"], to_date(r.get("date")), r.get("status") or "", r.get("supplier") or "",
                          r.get("supplier_name") or "", r.get("company") or "", bool(r.get("is_internal_supplier")),
                          r.get("i_item_code") or "", f(r.get("i_qty")), f(r.get("i_received_qty")),
                          r.get("i_sales_order") or ""))
    return out


# ----------------------------------------------------------------------------- allocation engine
@dataclass
class Allocation:
    line: SOLine
    allocate: bool                     # False: shown but not allocated (Draft / skip list)
    available_before: float = 0.0
    ready: float = 0.0
    available_after: float = 0.0
    picks: list[tuple[str, float]] = field(default_factory=list)
    grn_alloc: float = 0.0

    @property
    def bal_to_deliver(self) -> float:
        return self.line.yet_to_deliver - self.ready

    @property
    def status_colour(self) -> str:
        if self.ready <= 0:
            return "red"
        return "green" if self.bal_to_deliver <= 0 else "yellow"


def warehouse_preference(line: SOLine, stock: StockData, teamref: TeamRef,
                         _cache: dict | None = None) -> list[str]:
    """1) the customer's team warehouses, 2) GENERAL of the SO company, 3) any of the SO company,
    4) any other warehouse not marked NOT IN USE."""
    key = (norm(line.team), line.company)
    if _cache is not None and key in _cache:
        return _cache[key]
    whs = sorted(stock.warehouses)
    group = {w: teamref.warehouse_team.get(norm(w), "") for w in whs}
    usable = [w for w in whs if norm(group[w]) != "not in use"]
    team = norm(line.team)
    first = [w for w in usable if team and norm(group[w]) == team]
    second = [w for w in usable if norm(group[w]) == "general" and stock.warehouses[w] == line.company]
    third = [w for w in usable if stock.warehouses[w] == line.company]
    order: list[str] = []
    for w in first + second + third + usable:
        if w not in order:
            order.append(w)
    if _cache is not None:
        _cache[key] = order
    return order


def allocate(lines: list[SOLine], stock: StockData, teamref: TeamRef, rules: Rules,
             open_pos: list[POLine]) -> tuple[list[Allocation], dict[tuple[str, str], float]]:
    """FIFO by submission time. Returns (allocations, stock left per (item, warehouse))."""
    skip = {norm(s) for s in rules.get("allocation_skip_sales_orders", [])}
    remaining = dict(stock.qty)
    item_avail = defaultdict(float)
    for (i, _), q in remaining.items():
        item_avail[i] += q
    ordered = sorted(lines, key=lambda ln: (ln.submitted or "9999", ln.so, ln.row))
    pref_cache: dict = {}
    allocs = []
    for ln in ordered:
        can = "draft" not in norm(ln.status) and norm(ln.so) not in skip
        a = Allocation(ln, can, available_before=item_avail[ln.item_code])
        if can and ln.yet_to_deliver > 0 and item_avail[ln.item_code] > 0:
            need = min(ln.yet_to_deliver, item_avail[ln.item_code])
            for w in warehouse_preference(ln, stock, teamref, pref_cache):
                have = remaining.get((ln.item_code, w), 0)
                if have <= 0:
                    continue
                take = min(have, need - a.ready)
                remaining[(ln.item_code, w)] = have - take
                a.picks.append((w, take))
                a.ready += take
                if a.ready >= need:
                    break
            item_avail[ln.item_code] -= a.ready
        a.available_after = item_avail[ln.item_code]
        allocs.append(a)
    # Incoming purchase-order quantities go FIFO to lines still waiting for stock.
    grn = defaultdict(float)
    for p in open_pos:
        grn[p.item_code] += p.to_receive
    for a in allocs:
        if a.allocate and a.bal_to_deliver > 0 and grn[a.line.item_code] > 0:
            a.grn_alloc = min(a.bal_to_deliver, grn[a.line.item_code])
            grn[a.line.item_code] -= a.grn_alloc
    return allocs, remaining


# ----------------------------------------------------------------------------- ageing
BUCKETS = [f"{i}-{i+1} M" for i in range(12)] + ["> 1 Year", "No mfg date"]


def bucket_index(mfg: date | None, today: date) -> int:
    if not mfg:
        return len(BUCKETS) - 1
    months = (today - mfg).days / 30.4375
    return 12 if months >= 12 else max(0, int(months))


async def load_ageing(ctx: ReportContext, stock: StockData, warnings: list[str]) -> dict[tuple[str, str], list[float]]:
    """(item, warehouse) -> qty per age bucket, using batch manufacturing dates.
    Stock not covered by batches goes to the 'No mfg date' bucket."""
    cfg = ctx.field_map.get("batch_report", {})
    today = date.today()
    batch_qty: dict[tuple[str, str, str], float] = defaultdict(float)
    for company in sorted(set(stock.warehouses.values())):
        try:
            res = await ctx.adapter.run_report(ctx.erp, cfg.get("report_name", "Batch-Wise Balance History"),
                                               {"company": company, "from_date": cfg.get("date_filter_from", "2000-01-01"),
                                                "to_date": today.isoformat()})
        except Exception as e:  # noqa: BLE001
            warnings.append(f"Could not run the batch balance report for {company} ({e.__class__.__name__}); "
                            "ageing shows that stock as 'No mfg date'.")
            continue
        for r in res["rows"]:
            item = _pick(r, cfg.get("item", ["item"]))
            wh = _pick(r, cfg.get("warehouse", ["warehouse"]))
            batch = _pick(r, cfg.get("batch", ["batch"]))
            q = f(_pick(r, cfg.get("qty", ["balance_qty"])))
            if item and wh in stock.warehouses and batch and q > 0:
                batch_qty[(item, wh, batch)] += q
    bm = ctx.field_map.get("batch", {"doctype": "Batch", "fields": {"manufacturing_date": "manufacturing_date"}})
    mfg: dict[str, date | None] = {}
    names = sorted({b for (_, _, b) in batch_qty})
    mf = (await existing_fields(ctx, bm["doctype"], bm["fields"], warnings)).get("manufacturing_date")
    if mf:
        for part in chunks(names):
            for r in await ctx.adapter.list_all(ctx.erp, bm["doctype"], fields=["name", f"{mf} as mfg"],
                                                filters=[["name", "in", part]]):
                mfg[r["name"]] = to_date(r.get("mfg"))
    out: dict[tuple[str, str], list[float]] = {}
    covered = defaultdict(float)
    for (item, wh, batch), q in batch_qty.items():
        vec = out.setdefault((item, wh), [0.0] * len(BUCKETS))
        vec[bucket_index(mfg.get(batch), today)] += q
        covered[(item, wh)] += q
    for key, q in stock.qty.items():
        vec = out.setdefault(key, [0.0] * len(BUCKETS))
        rest = q - covered.get(key, 0)
        if rest > 1e-9:
            vec[-1] += rest
    return out


def _pick(row: dict, keys: list[str]):
    for k in keys:
        if row.get(k) not in (None, ""):
            return row[k]
    return None


def reserve_oldest_first(vec: list[float], reserved: float) -> list[float]:
    """Spread a reserved quantity over age buckets starting from the oldest (> 1 Year)."""
    out = [0.0] * len(vec)
    order = [12] + list(range(11, -1, -1)) + [13]
    left = reserved
    for i in order:
        if left <= 0:
            break
        take = min(vec[i], left)
        out[i] = take
        left -= take
    return out
