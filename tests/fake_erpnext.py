"""A tiny simulated ERPNext (Frappe v15 REST subset) for tests.

It mimics session-cookie login, role-based read permissions, /api/resource list/get with
fields (incl. `tabChild`.field and 'x as y'), filters, paging, get_count, getdoctype
and query_report.run.
"""
from __future__ import annotations

import json
import re
import secrets
from datetime import date, timedelta

from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse

USERS = {
    "sales@example.com": {"pwd": "sales-pass", "full_name": "Sara Sales", "roles": ["Sales User", "Employee"]},
    "boss@example.com": {"pwd": "boss-pass", "full_name": "Bob Boss", "roles": ["System Manager", "Sales Manager"]},
    "hr@example.com": {"pwd": "hr-pass", "full_name": "Hana HR", "roles": ["HR User"]},
}

# doctype -> roles allowed to read
PERMS = {
    "Quotation": {"Sales User", "Sales Manager", "System Manager"},
    "Sales Invoice": {"Sales User", "Accounts User", "System Manager"},
    "Salary Slip": {"HR User", "HR Manager"},
    "User": {"System Manager"},
}
for _dt in ("Warehouse", "Bin", "Item", "Batch", "Sales Order", "Purchase Order"):
    PERMS[_dt] = {"Stock User", "Sales Manager", "System Manager"}

META = {
    "Quotation": ["transaction_date", "party_name", "status", "custom_probability", "custom_country",
                  "custom_expected_closing_date", "customer_name", "company", "base_net_total"],
    "Quotation Item": ["brand", "item_code", "item_name", "qty", "base_net_rate", "base_net_amount", "description",
                       "custom_margin_percent", "custom_shipping_percent", "custom_customs_duty_percent"],
    "Sales Team": ["sales_person", "allocated_percentage"],
    "Sales Invoice": ["customer", "customer_name", "posting_date", "base_grand_total", "status", "company",
                      "custom_country"],
    "Sales Invoice Item": ["item_code", "brand", "qty", "base_net_rate", "base_net_amount", "sales_order",
                           "so_detail", "custom_margin_percent"],
    "Salary Slip": ["employee", "net_pay"],
    "Warehouse": ["company", "is_group", "disabled"],
    "Bin": ["item_code", "warehouse", "actual_qty", "stock_value"],
    "Item": ["item_code", "item_name", "description", "brand", "custom_part_number"],
    "Batch": ["item", "manufacturing_date"],
    "Sales Order": ["transaction_date", "custom_submission_date_time", "status", "company", "customer",
                    "customer_name", "po_no", "base_net_total"],
    "Sales Order Item": ["item_code", "brand", "qty", "delivered_qty", "base_net_rate", "base_net_amount",
                         "delivery_date", "custom_eta_history", "prevdoc_docname", "item_name", "description"],
    "Purchase Order": ["transaction_date", "status", "supplier", "supplier_name", "company", "is_internal_supplier"],
    "Purchase Order Item": ["item_code", "qty", "received_qty", "sales_order"],
}
CHILD = {"Quotation Item": "items", "Sales Team": "sales_team", "Sales Order Item": "items",
         "Purchase Order Item": "items", "Sales Invoice Item": "items"}

TODAY = date.today()


def _sii(code, brand, qty, rate, so="", so_detail="", margin=None):
    return {"name": f"sii-{secrets.token_hex(3)}", "item_code": code, "brand": brand, "qty": qty,
            "base_net_rate": rate, "base_net_amount": qty * rate, "sales_order": so, "so_detail": so_detail,
            "custom_margin_percent": margin}


def _si(name, posting, customer, person, item, company="Demo FZCO", country="UAE", docstatus=1):
    return {"name": name, "docstatus": docstatus, "customer": customer, "customer_name": customer,
            "posting_date": posting, "base_grand_total": item["base_net_amount"], "status": "Paid",
            "company": company, "custom_country": country, "items": [item],
            "sales_team": [{"sales_person": person, "allocated_percentage": 100}]}
MEA_CO, IN_CO = "Demo FZCO", "Avientek Electronics Trading PVT. LTD"


def _so(name, status, company, customer, submitted, items, person, po_no=""):
    return {"name": name, "docstatus": 0 if status == "Draft" else 1, "transaction_date": submitted[:10],
            "custom_submission_date_time": submitted, "status": status, "company": company, "customer": customer,
            "customer_name": customer, "po_no": po_no, "base_net_total": sum(i["base_net_amount"] for i in items),
            "items": items, "sales_team": [{"sales_person": person, "allocated_percentage": 100}]}


def _soi(code, brand, qty, delivered, rate, quotation="", row=None):
    return {"name": row or f"row-{secrets.token_hex(3)}", "item_code": code, "brand": brand, "qty": qty,
            "delivered_qty": delivered, "base_net_rate": rate, "base_net_amount": qty * rate,
            "delivery_date": "2026-12-31", "custom_eta_history": "ETA 20-Dec", "prevdoc_docname": quotation,
            "item_name": code, "description": code}


def _quote(name, date, status, prob, closing, customer, items, person):
    return {
        "name": name, "docstatus": 1 if status != "Draft" else 0, "transaction_date": date, "party_name": customer,
        "status": status, "custom_probability": prob, "custom_country": "UAE",
        "custom_expected_closing_date": closing, "customer_name": customer, "company": "Demo FZCO",
        "base_net_total": sum(i["base_net_amount"] for i in items), "items": items,
        "sales_team": [{"sales_person": person, "allocated_percentage": 100}],
    }


def _item(code, brand, qty, rate, margin=20, shipping=None, customs=None):
    return {"item_code": code, "brand": brand, "item_name": f"{brand} {code}", "qty": qty,
            "base_net_rate": rate, "base_net_amount": qty * rate, "description": f"<p>{code} desc</p>",
            "custom_margin_percent": margin, "custom_shipping_percent": shipping,
            "custom_customs_duty_percent": customs}


DATA = {
    "Quotation": [
        _quote("QN-0001", "2026-01-10", "Open", "75%", "2026-12-20", "Acme LLC",
               [_item("P-1", "Crestron", 2, 1000), _item("P-2", "Absen", 1, 500)], "MIDHUN"),
        _quote("QN-0002", "2026-02-05", "Open", "50%", "2027-01-15", "Beta Co",
               [_item("P-3", "SMART", 3, 200, margin=18, shipping=10)], "SALEH"),
        _quote("QN-0003", "2026-02-07", "Ordered", "75%", "2026-03-01", "Gamma",
               [_item("P-1", "Crestron", 1, 1000, margin=0)], "MIDHUN"),
        _quote("QN-0004", "2026-03-01", "Open", "10%", "2027-02-01", "Delta",
               [_item("P-4", "Epson", 5, 100, margin=10, customs=8)], "SALEH"),
        _quote("QN-0000", "2025-12-30", "Open", "75%", "2026-01-30", "Old Ltd",
               [_item("P-9", "Crestron", 1, 999)], "MIDHUN"),
    ],
    "Sales Invoice": [_si(f"SINV-{i:04d}", f"2026-11-{i:02d}", f"Cust {i % 3}", "MIDHUN",
                          _sii(f"G-{i}", "Crestron", 1, 100.0 * i, margin=20)) for i in range(1, 8)] + [
        _si("SINV-0008", "2026-11-08", "Acme LLC", "MIDHUN", _sii("P-1", "Crestron", 1, 1000, "SO-1", "so1-r1")),
        _si("SINV-0009", "2026-11-09", "Beta Co", "SALEH", _sii("P-3", "SMART", 3, 200, "SO-2", "so2-r1")),
        _si("SINV-0010", "2026-11-10", "Doha Co", "SALEH", _sii("P-4", "Epson", 5, 100, "SO-6", "so6-r1"),
            country="Qatar"),
        _si("SINV-0011", "2026-11-11", "Avientek Internal", "MIDHUN", _sii("X", "Crestron", 1, 999, margin=20)),
        _si("SINV-0012", "2026-11-12", "India Cust", "Dhiraj", _sii("P-5", "Epson", 2, 100, margin=12),
            company=IN_CO),
        _si("SINV-0013", "2026-11-13", "Cust 1", "Internal", _sii("X", "Crestron", 1, 999, margin=20)),
        _si("SINV-0014", "2026-11-14", "Cust 2", "SALEH", _sii("R-1", "Ribbon", 1, 367, margin=30)),
        _si("SINV-0015", "2026-11-15", "Cust 2", "SALEH", _sii("X", "Crestron", 1, 999, margin=20), docstatus=0),
    ],
    "Salary Slip": [{"name": "SAL-1", "docstatus": 1, "employee": "EMP-1", "net_pay": 5000}],
    "Warehouse": [
        {"name": "Stores - A", "company": MEA_CO, "is_group": 0, "disabled": 0},
        {"name": "T1-7SEAS - A", "company": MEA_CO, "is_group": 0, "disabled": 0},
        {"name": "DEMO-FZCO - A", "company": MEA_CO, "is_group": 0, "disabled": 0},
        {"name": "Stores - INDIA", "company": IN_CO, "is_group": 0, "disabled": 0},
        {"name": "All Warehouses - A", "company": MEA_CO, "is_group": 1, "disabled": 0},
    ],
    "Bin": [
        {"name": "b1", "item_code": "P-1", "warehouse": "Stores - A", "actual_qty": 5, "stock_value": 5 * 367.0},
        {"name": "b2", "item_code": "P-1", "warehouse": "T1-7SEAS - A", "actual_qty": 3, "stock_value": 3 * 367.0},
        {"name": "b3", "item_code": "P-2", "warehouse": "Stores - A", "actual_qty": 10, "stock_value": 10 * 183.5},
        {"name": "b4", "item_code": "P-1", "warehouse": "DEMO-FZCO - A", "actual_qty": 4, "stock_value": 4 * 367.0},
        {"name": "b5", "item_code": "P-5", "warehouse": "Stores - INDIA", "actual_qty": 7, "stock_value": 7 * 36.7},
    ],
    "Item": [
        {"name": "P-1", "item_code": "P-1", "item_name": "Crestron panel", "description": "<p>Touch panel</p>",
         "brand": "Crestron", "custom_part_number": "CR-P1"},
        {"name": "P-2", "item_code": "P-2", "item_name": "Absen tile", "description": "LED tile",
         "brand": "Absen", "custom_part_number": "AB-P2"},
        {"name": "P-5", "item_code": "P-5", "item_name": "Epson projector", "description": "Projector",
         "brand": "Epson", "custom_part_number": "EP-P5"},
    ],
    "Batch": [
        {"name": "B1", "item": "P-1", "manufacturing_date": (TODAY - timedelta(days=400)).isoformat()},
        {"name": "B2", "item": "P-1", "manufacturing_date": (TODAY - timedelta(days=45)).isoformat()},
    ],
    "Sales Order": [
        _so("SO-1", "To Deliver and Bill", MEA_CO, "Acme LLC", "2026-11-01 10:00:00",
            [_soi("P-1", "Crestron", 4, 0, 500, "QN-0003", row="so1-r1")], "MIDHUN"),
        _so("SO-2", "To Deliver and Bill", MEA_CO, "Beta Co", "2026-11-02 09:00:00",
            [_soi("P-1", "Crestron", 6, 1, 520, "QN-0002", row="so2-r1")], "SALEH"),
        _so("SO-3", "Draft", MEA_CO, "Gamma", "2026-10-01 09:00:00", [_soi("P-2", "Absen", 3, 0, 200)], "MIDHUN"),
        _so("SO-4", "To Deliver and Bill", MEA_CO, "Avientek Internal", "2026-09-01 09:00:00",
            [_soi("P-2", "Absen", 5, 0, 200)], "MIDHUN"),
        _so("SO-5", "To Deliver and Bill", IN_CO, "India Cust", "2026-11-03 09:00:00",
            [_soi("P-5", "Epson", 2, 0, 100)], "Dhiraj"),
        _so("SO-6", "Completed", MEA_CO, "Delta", "2026-08-01 09:00:00", [_soi("P-2", "Absen", 1, 1, 200, "QN-0004", row="so6-r1")], "SALEH"),
    ],
    "Purchase Order": [
        {"name": "PO-1", "docstatus": 1, "transaction_date": "2026-11-05", "status": "To Receive and Bill",
         "supplier": "Crestron Inc", "supplier_name": "Crestron Inc", "company": MEA_CO, "is_internal_supplier": 0,
         "items": [{"name": "pr1", "item_code": "P-1", "qty": 10, "received_qty": 2, "sales_order": "SO-2"}]},
        {"name": "PO-2", "docstatus": 1, "transaction_date": "2026-11-06", "status": "To Receive and Bill",
         "supplier": "Avientek Electronics", "supplier_name": "Avientek Electronics", "company": MEA_CO,
         "is_internal_supplier": 1, "items": [{"name": "pr2", "item_code": "P-2", "qty": 50, "received_qty": 0,
                                               "sales_order": ""}]},
    ],
}

BATCH_ROWS = {MEA_CO: [
    {"item": "P-1", "warehouse": "Stores - A", "batch": "B1", "balance_qty": 3},
    {"item": "P-1", "warehouse": "T1-7SEAS - A", "batch": "B2", "balance_qty": 3},
    {"item": "P-1", "warehouse": "DEMO-FZCO - A", "batch": "B1", "balance_qty": 4},
]}


def _match(value, op, target) -> bool:
    op = op.lower()
    if op == "=":
        return str(value) == str(target)
    if op == "!=":
        return str(value) != str(target)
    if op in (">", "<", ">=", "<="):
        a, b = (value, target)
        try:
            a, b = float(a), float(b)
        except (TypeError, ValueError):
            a, b = str(a or ""), str(b or "")
        return {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]
    if op == "like":
        pat = "^" + re.escape(str(target)).replace("%", ".*") + "$"
        return re.match(pat, str(value or ""), re.I) is not None
    if op == "in":
        return value in target
    raise ValueError(op)


def create_fake_erpnext() -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def request_line_limit(request: Request, call_next):
        # Like gunicorn on Frappe Cloud: request line longer than 4094 bytes -> 400.
        line = f"{request.method} {request.url.path}?{request.url.query} HTTP/1.1"
        if len(line) > 4094:
            return JSONResponse({"message": f"Request Line is too large ({len(line)} > 4094)"}, status_code=400)
        return await call_next(request)
    sessions: dict[str, str] = {}
    app.state.sessions = sessions

    def user_of(request: Request) -> str:
        return sessions.get(request.cookies.get("sid", ""), "Guest")

    def deny(msg="Not permitted"):
        return JSONResponse({"exc_type": "PermissionError", "_server_messages": json.dumps(
            [json.dumps({"message": msg})])}, status_code=403)

    def can_read(user, doctype):
        if user == "Guest":
            return False
        return bool(PERMS.get(doctype, set()) & set(USERS[user]["roles"]))

    @app.post("/api/method/login")
    async def login(usr: str = Form(...), pwd: str = Form(...)):
        u = USERS.get(usr)
        if not u or u["pwd"] != pwd:
            return JSONResponse({"exc_type": "AuthenticationError", "message": "Invalid login credentials"},
                                status_code=401)
        sid = secrets.token_hex(8)
        sessions[sid] = usr
        resp = JSONResponse({"message": "Logged In", "home_page": "/app", "full_name": u["full_name"]})
        resp.set_cookie("sid", sid)
        return resp

    @app.get("/api/method/logout")
    async def logout(request: Request):
        sessions.pop(request.cookies.get("sid", ""), None)
        return {"message": None}

    @app.get("/api/method/frappe.auth.get_logged_user")
    async def logged_user(request: Request):
        u = user_of(request)
        if u == "Guest":
            return JSONResponse({"exc_type": "AuthenticationError"}, status_code=401)
        return {"message": u}

    @app.get("/api/method/frappe.core.doctype.user.user.get_roles")
    async def roles(request: Request):
        u = user_of(request)
        if u == "Guest":
            return deny()
        return {"message": USERS[u]["roles"] + ["All", "Guest"]}

    @app.get("/api/method/frappe.desk.form.load.getdoctype")
    async def getdoctype(doctype: str, request: Request):
        if user_of(request) == "Guest":
            return deny()
        fields = [{"fieldname": f, "label": f.replace("_", " ").title(), "fieldtype": "Data"}
                  for f in META.get(doctype, [])]
        return {"docs": [{"name": doctype, "fields": fields}]}

    @app.get("/api/method/frappe.client.get_count")
    async def get_count(doctype: str, request: Request, filters: str | None = None):
        if not can_read(user_of(request), doctype):
            return deny()
        rows = _apply_filters(doctype, DATA.get(doctype, []), json.loads(filters) if filters else [])
        return {"message": len(rows)}

    @app.get("/api/method/frappe.desk.query_report.run")
    async def run_report(report_name: str, request: Request, filters: str = "{}"):
        if user_of(request) == "Guest":
            return deny()
        if report_name == "Batch-Wise Balance History":
            company = json.loads(filters).get("company")
            return {"message": {"columns": [{"fieldname": k, "label": k} for k in
                                            ("item", "warehouse", "batch", "balance_qty")],
                                "result": BATCH_ROWS.get(company, [])}}
        return {"message": {"columns": [{"fieldname": "customer", "label": "Customer"},
                                        "Outstanding:Currency:120"],
                            "result": [["Cust 1", 100.0], {"customer": "Cust 2", "outstanding": 50.0}]}}

    @app.post("/api/method/frappe.client.get_list")
    async def client_get_list(request: Request):
        q = await request.form()
        rows = list_rows(q["doctype"], q, request)
        return rows if isinstance(rows, JSONResponse) else {"message": rows}

    @app.post("/api/method/frappe.client.get_count")
    async def client_get_count(request: Request):
        q = await request.form()
        if not can_read(user_of(request), q["doctype"]):
            return deny()
        return {"message": len(_apply_filters(q["doctype"], DATA.get(q["doctype"], []),
                                              json.loads(q.get("filters") or "[]")))}

    @app.get("/api/resource/{doctype}")
    async def list_resource(doctype: str, request: Request):
        rows = list_rows(doctype, request.query_params, request)
        return rows if isinstance(rows, JSONResponse) else {"data": rows}

    def list_rows(doctype, q, request):
        user = user_of(request)
        if not can_read(user, doctype):
            return deny()
        fields = json.loads(q.get("fields", '["name"]'))
        filters = json.loads(q.get("filters", "[]"))
        start, length = int(q.get("limit_start", 0)), int(q.get("limit_page_length", 20))
        docs = _apply_filters(doctype, DATA.get(doctype, []), filters)
        docs = sorted(docs, key=lambda d: d["name"])
        rows = []
        for d in docs:
            rows.extend(_project(doctype, d, fields))
        return rows[start:start + length]

    @app.get("/api/resource/{doctype}/{name}")
    async def get_resource(doctype: str, name: str, request: Request):
        if not can_read(user_of(request), doctype):
            return deny()
        for d in DATA.get(doctype, []):
            if d["name"] == name:
                return {"data": d}
        return JSONResponse({"exc_type": "DoesNotExistError", "message": f"{doctype} {name} not found"},
                            status_code=404)

    return app


def _apply_filters(doctype, docs, filters):
    out = []
    for d in docs:
        ok = True
        for f in filters:
            if len(f) == 4:
                _, field, op, val = f
            else:
                field, op, val = f
            if not _match(d.get(field), op, val):
                ok = False
                break
        if ok:
            out.append(d)
    return out


FIELD_RE = re.compile(r"^(?:`tab(?P<child>[^`]+)`\.)?(?P<field>\w+)(?:\s+as\s+(?P<alias>\w+))?$", re.I)


def _project(doctype, doc, fields):
    parsed = [FIELD_RE.match(f.strip()) for f in fields]
    child_names = {m.group("child") for m in parsed if m and m.group("child") and m.group("child") != doctype}
    child = next(iter(child_names), None)
    child_rows = doc.get(CHILD.get(child, ""), []) if child else [None]
    out = []
    for crow in child_rows or [None]:
        row = {}
        for m in parsed:
            if not m:
                continue
            key = m.group("alias") or m.group("field")
            src = crow if m.group("child") and m.group("child") != doctype else doc
            row[key] = (src or {}).get(m.group("field"))
        out.append(row)
    return out
