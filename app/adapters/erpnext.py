"""ERPNext / Frappe adapter (tested against the Frappe v15 REST API).

Each logged-in user gets their own httpx client holding *their* ERPNext session
cookie, so every request runs with that user's roles and permissions and cookies
can never leak between users.
"""
from __future__ import annotations

import json
from typing import Any, Callable
from urllib.parse import quote

import httpx

from .base import (
    ERPAdapter, ERPAuthError, ERPError, ERPPermissionError, ERPSession, Filters, UserProfile,
)

LAYOUT_FIELDTYPES = {"Section Break", "Column Break", "Tab Break", "HTML", "Fold", "Heading", "Button"}
TABLE_FIELDTYPES = {"Table", "Table MultiSelect"}
# Frappe Cloud's gunicorn rejects request lines over 4094 bytes ("Request Line is too
# large"). Longer queries (big "in" filters, many child-table fields) go as a POST body.
MAX_GET_URL = 3000


class ERPNextAdapter(ERPAdapter):
    name = "erpnext"
    display_name = "ERPNext"

    def __init__(self, base_url: str, transport_factory: Callable[[], httpx.AsyncBaseTransport] | None = None,
                 timeout: float = 60.0):
        if not base_url:
            raise ValueError("ERP_BASE_URL is not set")
        self.base_url = base_url.rstrip("/")
        self._transport_factory = transport_factory
        self._timeout = timeout

    # ------------------------------------------------------------------ helpers
    def _new_client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"base_url": self.base_url, "timeout": self._timeout,
                                  "headers": {"Accept": "application/json"}}
        if self._transport_factory:
            kwargs["transport"] = self._transport_factory()
        return httpx.AsyncClient(**kwargs)

    @staticmethod
    def _client(session: ERPSession) -> httpx.AsyncClient:
        client = session.data.get("client")
        if client is None:
            raise ERPAuthError("Your ERPNext session has ended. Please log in again.")
        return client

    @staticmethod
    def _error_message(resp: httpx.Response) -> tuple[str, str]:
        exc_type, msg = "", ""
        try:
            body = resp.json()
            exc_type = body.get("exc_type") or ""
            msg = body.get("message") or ""
            if not msg and body.get("_server_messages"):
                msgs = json.loads(body["_server_messages"])
                if msgs:
                    first = json.loads(msgs[0]) if isinstance(msgs[0], str) else msgs[0]
                    msg = first.get("message", "")
            if not isinstance(msg, str):
                msg = json.dumps(msg)[:300]
        except Exception:  # noqa: BLE001 - non-JSON error page
            msg = resp.text[:300]
        return exc_type, msg

    async def _request(self, session: ERPSession, method: str, url: str, **kwargs) -> Any:
        client = self._client(session)
        try:
            resp = await client.request(method, url, **kwargs)
        except httpx.HTTPError as e:
            raise ERPError(f"Could not reach ERPNext: {e.__class__.__name__}") from e
        if resp.status_code < 400:
            return resp.json()
        exc_type, msg = self._error_message(resp)
        if resp.status_code == 401 or exc_type in ("AuthenticationError", "SessionExpired", "CSRFTokenError"):
            raise ERPAuthError("Your ERPNext session has ended. Please log in again.")
        if resp.status_code == 403 or exc_type == "PermissionError":
            if not await self._still_logged_in(client):
                raise ERPAuthError("Your ERPNext session has ended. Please log in again.")
            raise ERPPermissionError(
                "ERPNext says you don't have permission for this." + (f" ({_strip_html(msg)})" if msg else ""))
        if resp.status_code == 404 or exc_type == "DoesNotExistError":
            raise ERPError("Not found in ERPNext." + (f" ({_strip_html(msg)})" if msg else ""))
        raise ERPError(f"ERPNext error {resp.status_code}: {_strip_html(msg) or exc_type or 'unknown error'}")

    async def _still_logged_in(self, client: httpx.AsyncClient) -> bool:
        try:
            r = await client.get("/api/method/frappe.auth.get_logged_user")
            return r.status_code == 200 and r.json().get("message") not in (None, "Guest")
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ auth
    async def login(self, username: str, password: str) -> ERPSession:
        client = self._new_client()
        try:
            resp = await client.post("/api/method/login", data={"usr": username, "pwd": password})
        except httpx.HTTPError as e:
            await client.aclose()
            raise ERPError(f"Could not reach ERPNext: {e.__class__.__name__}") from e
        if resp.status_code != 200:
            await client.aclose()
            raise ERPAuthError("Login failed. Check your ERPNext email and password.")
        body = resp.json()
        session = ERPSession(data={"client": client},
                             profile=UserProfile(user_id=username, full_name=body.get("full_name") or username))
        try:
            user = (await self._request(session, "GET", "/api/method/frappe.auth.get_logged_user"))["message"]
            session.profile.user_id = user
            session.profile.roles = await self._get_roles(session, user)
        except Exception:
            await client.aclose()
            raise
        return session

    async def _get_roles(self, session: ERPSession, user: str) -> list[str]:
        try:
            data = await self._request(session, "GET", "/api/method/frappe.core.doctype.user.user.get_roles")
            roles = data.get("message") or []
        except ERPError:
            doc = await self.get_record(session, "User", user)
            roles = [r.get("role") for r in doc.get("roles", []) if r.get("role")]
        return sorted({r for r in roles if r not in ("All", "Guest")})

    async def logout(self, session: ERPSession) -> None:
        client = session.data.pop("client", None)
        if client is None:
            return
        try:
            await client.get("/api/method/logout")
        except Exception:  # noqa: BLE001
            pass
        await client.aclose()

    # ------------------------------------------------------------------ reads
    async def list_records(self, session, entity, fields=None, filters=None, order_by=None,
                           group_by=None, limit=50, offset=0) -> list[dict]:
        params: dict[str, Any] = {
            "fields": json.dumps(fields or ["name"]),
            "limit_start": int(offset),
            "limit_page_length": int(limit),
        }
        if filters:
            params["filters"] = json.dumps(filters)
        if order_by:
            params["order_by"] = order_by
        if group_by:
            params["group_by"] = group_by
        url = f"/api/resource/{quote(entity)}"
        if _url_length(url, params) <= MAX_GET_URL:
            data = await self._request(session, "GET", url, params=params)
            return data.get("data", [])
        data = await self._request(session, "POST", "/api/method/frappe.client.get_list",
                                   data={"doctype": entity, **params})
        return data.get("message") or []

    async def get_record(self, session, entity, name) -> dict:
        data = await self._request(session, "GET", f"/api/resource/{quote(entity)}/{quote(str(name), safe='')}")
        return data.get("data", {})

    async def count(self, session, entity, filters=None) -> int:
        params = {"doctype": entity}
        if filters:
            params["filters"] = json.dumps(filters)
        method = "GET" if _url_length("/api/method/frappe.client.get_count", params) <= MAX_GET_URL else "POST"
        kw = {"params": params} if method == "GET" else {"data": params}
        data = await self._request(session, method, "/api/method/frappe.client.get_count", **kw)
        return int(data.get("message") or 0)

    async def describe(self, session, entity) -> dict:
        data = await self._request(session, "GET", "/api/method/frappe.desk.form.load.getdoctype",
                                   params={"doctype": entity})
        docs = data.get("docs") or []
        main = next((d for d in docs if d.get("name") == entity), docs[0] if docs else {})
        fields, child_tables = [], []
        for f in main.get("fields", []):
            ftype = f.get("fieldtype")
            if ftype in LAYOUT_FIELDTYPES:
                continue
            item = {"name": f.get("fieldname"), "label": f.get("label"), "type": ftype}
            if f.get("options") and ftype in ("Link", "Select", *TABLE_FIELDTYPES):
                item["options"] = f.get("options")
            fields.append(item)
            if ftype in TABLE_FIELDTYPES:
                child_tables.append({"field": f.get("fieldname"), "entity": f.get("options")})
        return {"entity": entity, "fields": fields, "child_tables": child_tables,
                "is_submittable": bool(main.get("is_submittable"))}

    async def run_report(self, session, report_name, filters=None) -> dict:
        data = await self._request(session, "GET", "/api/method/frappe.desk.query_report.run",
                                   params={"report_name": report_name, "filters": json.dumps(filters or {})})
        msg = data.get("message") or {}
        columns = [_normalise_column(c) for c in msg.get("columns", [])]
        rows = []
        for r in msg.get("result", []):
            if isinstance(r, dict):
                rows.append(r)
            elif isinstance(r, list):
                rows.append({c["name"]: v for c, v in zip(columns, r)})
        return {"columns": columns, "rows": rows}

    def record_url(self, entity: str, name: str) -> str | None:
        slug = entity.lower().replace(" ", "-")
        return f"{self.base_url}/app/{slug}/{quote(str(name), safe='')}"

    def prompt_hints(self) -> str:
        return (
            "ERPNext notes:\n"
            "- Entities are DocTypes, e.g. Customer, Supplier, Item, Quotation, Sales Order, Sales Invoice, "
            "Delivery Note, Purchase Order, Purchase Invoice, Payment Entry, Journal Entry, Stock Ledger Entry, "
            "Bin, Warehouse, Employee, Leave Application, Attendance, Salary Slip, Project, Task, Lead, Opportunity.\n"
            "- docstatus: 0 = Draft, 1 = Submitted, 2 = Cancelled. Use docstatus=1 for real transactions.\n"
            "- Child-table fields can be requested with backtick syntax, e.g. fields "
            "[\"name\", \"`tabSales Order Item`.item_code\", \"`tabSales Order Item`.qty\"].\n"
            "- Aggregates work with group_by, e.g. fields [\"customer\", \"sum(base_grand_total) as total\"] "
            "with group_by \"customer\".\n"
            "- Current stock per item/warehouse is in the Bin doctype (actual_qty, reserved_qty, projected_qty).\n"
            "- Standard reports (e.g. 'Accounts Receivable', 'General Ledger', 'Stock Balance', 'Stock Ageing', "
            "'Sales Analytics') can be run with run_erp_report; most need 'company' and date filters."
        )


def _url_length(path: str, params: dict) -> int:
    return len(str(httpx.URL(path, params=params)))


def _normalise_column(c: Any) -> dict:
    if isinstance(c, dict):
        return {"name": c.get("fieldname") or c.get("label"), "label": c.get("label") or c.get("fieldname"),
                "type": c.get("fieldtype")}
    # legacy "Label:Type/Options:Width" strings
    parts = str(c).split(":")
    label = parts[0]
    ftype = parts[1].split("/")[0] if len(parts) > 1 else "Data"
    return {"name": label.lower().replace(" ", "_"), "label": label, "type": ftype}


def _strip_html(s: str) -> str:
    import re
    return re.sub(r"<[^>]+>", "", s or "").strip()[:300]
