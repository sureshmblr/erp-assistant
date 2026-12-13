"""ERP-agnostic adapter interface.

The assistant core, the AI tools and the fixed reports only talk to an ERPAdapter.
Supporting another ERP (Odoo, SAP, Tally, ...) means writing one new adapter class
that implements these methods; nothing else in the app needs to change.

Every call takes the *user's own* ERP session, so the ERP enforces that user's
roles and permissions. Adapters must stay read-only for v1.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class ERPError(Exception):
    """Generic ERP failure. Message is safe to show to the user."""


class ERPAuthError(ERPError):
    """Login failed or the ERP session has expired."""


class ERPPermissionError(ERPError):
    """The user is not permitted to read this data in the ERP."""


@dataclass
class UserProfile:
    user_id: str
    full_name: str
    roles: list[str] = field(default_factory=list)


@dataclass
class ERPSession:
    """Opaque per-user ERP credentials (e.g. a session cookie). Never sent to the browser."""
    data: dict[str, Any]
    profile: UserProfile


Filters = list[list[Any]]  # [[field, operator, value], ...]


class ERPAdapter(ABC):
    #: short identifier, e.g. "erpnext"
    name: str = "base"
    #: human-friendly product name used in prompts
    display_name: str = "ERP"

    @abstractmethod
    async def login(self, username: str, password: str) -> ERPSession: ...

    @abstractmethod
    async def logout(self, session: ERPSession) -> None: ...

    @abstractmethod
    async def list_records(
        self,
        session: ERPSession,
        entity: str,
        fields: list[str] | None = None,
        filters: Filters | None = None,
        order_by: str | None = None,
        group_by: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict]: ...

    async def list_all(
        self,
        session: ERPSession,
        entity: str,
        fields: list[str] | None = None,
        filters: Filters | None = None,
        order_by: str | None = None,
        page_size: int = 500,
        max_rows: int = 100_000,
    ) -> list[dict]:
        """Page through every matching record (used by fixed reports)."""
        rows: list[dict] = []
        offset = 0
        while len(rows) < max_rows:
            page = await self.list_records(
                session, entity, fields=fields, filters=filters,
                order_by=order_by, limit=page_size, offset=offset,
            )
            rows.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return rows

    @abstractmethod
    async def get_record(self, session: ERPSession, entity: str, name: str) -> dict: ...

    @abstractmethod
    async def count(self, session: ERPSession, entity: str, filters: Filters | None = None) -> int: ...

    @abstractmethod
    async def describe(self, session: ERPSession, entity: str) -> dict:
        """Return {"entity", "fields": [{"name","label","type","options"}], "child_tables": [...]}."""

    @abstractmethod
    async def run_report(self, session: ERPSession, report_name: str, filters: dict | None = None) -> dict:
        """Run a report defined inside the ERP. Returns {"columns": [...], "rows": [...]}."""

    def record_url(self, entity: str, name: str) -> str | None:
        """Link to open a record in the ERP's own UI, if it has one."""
        return None

    def prompt_hints(self) -> str:
        """ERP-specific guidance for the AI (naming conventions, common entities)."""
        return ""
