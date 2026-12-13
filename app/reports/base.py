"""Fixed (coded and tested) reports.

A fixed report runs the same business rules every time, so its numbers are
repeatable. The AI can start one with run_fixed_report, but never computes it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..adapters import ERPAdapter, ERPSession
from ..storage import Storage


@dataclass
class ReportParam:
    name: str
    label: str
    type: str = "text"          # text | date | select
    default: Any = None
    options: list[str] | None = None
    help: str = ""

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass
class ReportContext:
    adapter: ERPAdapter
    erp: ERPSession
    storage: Storage
    field_map: dict
    org: dict
    params: dict
    is_admin: bool


@dataclass
class ReportOutput:
    filename: str
    content: bytes
    summary: str
    warnings: list[str] = field(default_factory=list)
    media_type: str = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class FixedReport:
    id: str = ""
    title: str = ""
    description: str = ""
    #: ERP roles allowed to run it. Empty = everyone. Admins can always run every report.
    allowed_roles: set[str] = set()
    params: list[ReportParam] = []
    #: ERP adapters this report supports (reports use ERP-specific field maps)
    erp_types: set[str] = {"erpnext"}

    def allowed(self, roles: list[str], is_admin: bool) -> bool:
        return is_admin or not self.allowed_roles or bool(self.allowed_roles & set(roles))

    def resolve_params(self, given: dict) -> dict:
        out = {}
        for p in self.params:
            val = given.get(p.name, p.default)
            if p.type == "select" and p.options and val not in p.options:
                val = p.default
            out[p.name] = val
        return out

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "description": self.description,
                "params": [p.as_dict() for p in self.params]}

    async def run(self, ctx: ReportContext) -> ReportOutput:  # pragma: no cover - abstract
        raise NotImplementedError
