"""Read-only tools the AI can call. Every ERP call runs with the logged-in user's session."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ..adapters import ERPAdapter, ERPAuthError, ERPError
from ..config import load_json_config
from ..refdata import TeamRef, read_workbook_preview
from ..reports import REPORTS, ReportContext
from ..sessions import AppSession
from ..storage import Storage

MAX_RESULT_CHARS = 30_000
MAX_LIST_LIMIT = 500

FILTERS_SCHEMA = {
    "type": "array",
    "description": "List of [field, operator, value]. Operators: =, !=, >, <, >=, <=, like, not like, in, "
                   "not in, between, is (value 'set' or 'not set'). Example: [[\"status\",\"=\",\"Open\"], "
                   "[\"transaction_date\",\">=\",\"2026-01-01\"]]",
    "items": {"type": "array"},
}

TOOLS: list[dict] = [
    {
        "name": "list_records",
        "description": "Search records of one ERP entity (doctype) with optional fields, filters, sorting, "
                       "grouping and aggregates. Use for lists, totals and summaries.",
        "input_schema": {
            "type": "object",
            "properties": {
                "entity": {"type": "string", "description": "e.g. 'Sales Invoice'"},
                "fields": {"type": "array", "items": {"type": "string"},
                           "description": "Field names; aggregates like 'sum(base_grand_total) as total' allowed"},
                "filters": FILTERS_SCHEMA,
                "order_by": {"type": "string", "description": "e.g. 'posting_date desc'"},
                "group_by": {"type": "string"},
                "limit": {"type": "integer", "description": f"Max rows (default 50, max {MAX_LIST_LIMIT})"},
            },
            "required": ["entity"],
        },
    },
    {
        "name": "count_records",
        "description": "Count records of an entity matching filters.",
        "input_schema": {
            "type": "object",
            "properties": {"entity": {"type": "string"}, "filters": FILTERS_SCHEMA},
            "required": ["entity"],
        },
    },
    {
        "name": "get_record",
        "description": "Fetch one full record (including child tables such as items) by its ID/name.",
        "input_schema": {
            "type": "object",
            "properties": {"entity": {"type": "string"}, "name": {"type": "string"}},
            "required": ["entity", "name"],
        },
    },
    {
        "name": "describe_entity",
        "description": "List the fields (names, labels, types) and child tables of an entity. Use before "
                       "querying an unfamiliar entity or custom fields.",
        "input_schema": {
            "type": "object",
            "properties": {"entity": {"type": "string"}},
            "required": ["entity"],
        },
    },
    {
        "name": "run_erp_report",
        "description": "Run a report that exists inside the ERP (e.g. 'Accounts Receivable', 'Stock Balance', "
                       "'General Ledger') with its filters.",
        "input_schema": {
            "type": "object",
            "properties": {"report_name": {"type": "string"}, "filters": {"type": "object"}},
            "required": ["report_name"],
        },
    },
    {
        "name": "run_fixed_report",
        "description": "Generate one of the organisation's fixed Excel reports. The file is attached to your "
                       "answer automatically; summarise the result for the user.",
        "input_schema": {
            "type": "object",
            "properties": {"report_id": {"type": "string"}, "params": {"type": "object"}},
            "required": ["report_id"],
        },
    },
    {
        "name": "get_team_reference",
        "description": "Organisation reference data uploaded by admins: sales person -> team, "
                       "warehouse -> team, brand -> product manager.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_my_uploads",
        "description": "List Excel files this user uploaded to the app.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "read_upload",
        "description": "Read rows from one of the user's uploaded Excel files.",
        "input_schema": {
            "type": "object",
            "properties": {
                "upload_id": {"type": "integer"},
                "sheet": {"type": "string"},
                "offset": {"type": "integer"},
                "max_rows": {"type": "integer", "description": "default 200, max 1000"},
            },
            "required": ["upload_id"],
        },
    },
]


@dataclass
class Attachment:
    id: str
    filename: str
    label: str


@dataclass
class ToolRunner:
    adapter: ERPAdapter
    storage: Storage
    session: AppSession
    erp_type: str
    attachments: list[Attachment] = field(default_factory=list)
    tables: list[tuple[str, list[str], list[dict]]] = field(default_factory=list)

    async def run(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        """Returns (result_text, is_error)."""
        if not isinstance(args, dict):
            return "Invalid tool input.", True
        handler = getattr(self, f"_t_{name}", None)
        if handler is None:
            return f"Unknown tool {name}", True
        try:
            result = await handler(**args)
        except ERPAuthError:
            raise  # session ended: log the user out instead of letting the AI carry on
        except ERPError as e:
            return str(e), True
        except TypeError as e:
            return f"Invalid arguments: {e}", True
        text = json.dumps(result, default=str, ensure_ascii=False)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + ' ... [TRUNCATED: narrow the query, use fewer fields, or aggregate]'
        return text, False

    @property
    def erp(self):
        return self.session.erp

    def _keep_table(self, title: str, rows: list[dict]):
        if rows and isinstance(rows[0], dict) and len(self.tables) < 5:
            cols: list[str] = []
            for r in rows:
                for k in r:
                    if k not in cols:
                        cols.append(k)
            self.tables.append((title, cols, rows))

    async def _t_list_records(self, entity, fields=None, filters=None, order_by=None, group_by=None, limit=50):
        limit = max(1, min(int(limit or 50), MAX_LIST_LIMIT))
        rows = await self.adapter.list_records(self.erp, entity, fields=fields, filters=filters,
                                               order_by=order_by, group_by=group_by, limit=limit)
        self._keep_table(entity, rows)
        out: dict[str, Any] = {"entity": entity, "count": len(rows), "rows": rows}
        if len(rows) == limit:
            out["note"] = f"Result hit the limit of {limit}; there may be more rows."
        if rows and "name" in rows[0] and not group_by:
            out["link_example"] = self.adapter.record_url(entity, rows[0]["name"])
        return out

    async def _t_count_records(self, entity, filters=None):
        return {"entity": entity, "count": await self.adapter.count(self.erp, entity, filters)}

    async def _t_get_record(self, entity, name):
        doc = await self.adapter.get_record(self.erp, entity, name)
        return {"record": doc, "url": self.adapter.record_url(entity, name)}

    async def _t_describe_entity(self, entity):
        return await self.adapter.describe(self.erp, entity)

    async def _t_run_erp_report(self, report_name, filters=None):
        res = await self.adapter.run_report(self.erp, report_name, filters or {})
        self._keep_table(report_name, res["rows"])
        return {"columns": res["columns"], "row_count": len(res["rows"]), "rows": res["rows"][:300]}

    async def _t_run_fixed_report(self, report_id, params=None):
        report = REPORTS.get(report_id)
        prof = self.erp.profile
        if not report or self.erp_type not in report.erp_types:
            return {"error": f"No fixed report '{report_id}'. Available: {list(REPORTS)}"}
        if not report.allowed(prof.roles, self.session.is_admin):
            return {"error": "Your role is not allowed to run this report."}
        ctx = ReportContext(adapter=self.adapter, erp=self.erp, storage=self.storage,
                            field_map=load_json_config("field_map.json"), org=load_json_config("org.json"),
                            params=report.resolve_params(params or {}), is_admin=self.session.is_admin)
        out = await report.run(ctx)
        fid = self.session.add_file(out.filename, out.content, out.media_type)
        self.attachments.append(Attachment(fid, out.filename, report.title))
        return {"summary": out.summary, "warnings": out.warnings, "file": out.filename}

    async def _t_get_team_reference(self):
        ref = TeamRef.load(self.storage.refdata_path("team_ref"))
        if not ref.person_team:
            return {"error": "TEAM_REF has not been uploaded by an admin yet."}
        return {"sales_person_to_team": ref.person_team, "warehouse_to_team": ref.warehouse_team,
                "brand_to_product_manager": ref.brand_pm}

    async def _t_list_my_uploads(self):
        return {"uploads": self.storage.list_uploads(self.erp.profile.user_id)}

    async def _t_read_upload(self, upload_id, sheet=None, offset=0, max_rows=200):
        path = self.storage.get_upload_path(self.erp.profile.user_id, int(upload_id))
        if not path or not path.exists():
            return {"error": "Upload not found."}
        try:
            res = read_workbook_preview(path, sheet, max(1, min(int(max_rows or 200), 1000)), int(offset or 0))
        except Exception as e:  # noqa: BLE001 - bad/corrupt file
            return {"error": f"Could not read the file as Excel: {e.__class__.__name__}"}
        return res
