"""A tiny simulated ERPNext (Frappe v15 REST subset) for tests.

It mimics session-cookie login, role-based read permissions, /api/resource list/get with
fields (incl. `tabChild`.field and 'x as y'), filters, paging, get_count, getdoctype
and query_report.run.
"""
from __future__ import annotations

import json
import re
import secrets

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

META = {
    "Quotation": ["transaction_date", "party_name", "status", "custom_probability", "custom_country",
                  "custom_expected_closing_date", "customer_name", "company", "base_net_total"],
    "Quotation Item": ["brand", "item_code", "item_name", "qty", "base_net_rate", "base_net_amount", "description"],
    "Sales Team": ["sales_person", "allocated_percentage"],
    "Sales Invoice": ["customer", "posting_date", "base_grand_total", "status"],
    "Salary Slip": ["employee", "net_pay"],
}
CHILD = {"Quotation Item": "items", "Sales Team": "sales_team"}


def _quote(name, date, status, prob, closing, customer, items, person):
    return {
        "name": name, "docstatus": 1 if status != "Draft" else 0, "transaction_date": date, "party_name": customer,
        "status": status, "custom_probability": prob, "custom_country": "UAE",
        "custom_expected_closing_date": closing, "customer_name": customer, "company": "Demo FZCO",
        "base_net_total": sum(i["base_net_amount"] for i in items), "items": items,
        "sales_team": [{"sales_person": person, "allocated_percentage": 100}],
    }


def _item(code, brand, qty, rate):
    return {"item_code": code, "brand": brand, "item_name": f"{brand} {code}", "qty": qty,
            "base_net_rate": rate, "base_net_amount": qty * rate, "description": f"<p>{code} desc</p>"}


DATA = {
    "Quotation": [
        _quote("QN-0001", "2026-01-10", "Open", "75%", "2026-12-20", "Acme LLC",
               [_item("P-1", "Crestron", 2, 1000), _item("P-2", "Absen", 1, 500)], "MIDHUN"),
        _quote("QN-0002", "2026-02-05", "Open", "50%", "2027-01-15", "Beta Co",
               [_item("P-3", "SMART", 3, 200)], "SALEH"),
        _quote("QN-0003", "2026-02-07", "Ordered", "75%", "2026-03-01", "Gamma",
               [_item("P-1", "Crestron", 1, 1000)], "MIDHUN"),
        _quote("QN-0004", "2026-03-01", "Open", "10%", "2027-02-01", "Delta",
               [_item("P-4", "Epson", 5, 100)], "SALEH"),
        _quote("QN-0000", "2025-12-30", "Open", "75%", "2026-01-30", "Old Ltd",
               [_item("P-9", "Crestron", 1, 999)], "MIDHUN"),
    ],
    "Sales Invoice": [{"name": f"SINV-{i:04d}", "docstatus": 1, "customer": f"Cust {i % 3}",
                       "posting_date": f"2026-11-{i:02d}", "base_grand_total": 100.0 * i, "status": "Paid"}
                      for i in range(1, 8)],
    "Salary Slip": [{"name": "SAL-1", "docstatus": 1, "employee": "EMP-1", "net_pay": 5000}],
}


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
    async def run_report(report_name: str, request: Request):
        if user_of(request) == "Guest":
            return deny()
        return {"message": {"columns": [{"fieldname": "customer", "label": "Customer"},
                                        "Outstanding:Currency:120"],
                            "result": [["Cust 1", 100.0], {"customer": "Cust 2", "outstanding": 50.0}]}}

    @app.get("/api/resource/{doctype}")
    async def list_resource(doctype: str, request: Request):
        user = user_of(request)
        if not can_read(user, doctype):
            return deny()
        q = request.query_params
        fields = json.loads(q.get("fields", '["name"]'))
        filters = json.loads(q.get("filters", "[]"))
        start, length = int(q.get("limit_start", 0)), int(q.get("limit_page_length", 20))
        docs = _apply_filters(doctype, DATA.get(doctype, []), filters)
        docs = sorted(docs, key=lambda d: d["name"])
        rows = []
        for d in docs:
            rows.extend(_project(doctype, d, fields))
        return {"data": rows[start:start + length]}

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
    child_names = {m.group("child") for m in parsed if m and m.group("child")}
    child = next(iter(child_names), None)
    child_rows = doc.get(CHILD.get(child, ""), []) if child else [None]
    out = []
    for crow in child_rows or [None]:
        row = {}
        for m in parsed:
            if not m:
                continue
            key = m.group("alias") or m.group("field")
            src = crow if m.group("child") else doc
            row[key] = (src or {}).get(m.group("field"))
        out.append(row)
    return out
