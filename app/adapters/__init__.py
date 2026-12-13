"""Adapter factory. Register new ERP adapters here."""
from __future__ import annotations

from ..config import Settings
from .base import ERPAdapter, ERPAuthError, ERPError, ERPPermissionError, ERPSession, UserProfile

__all__ = ["ERPAdapter", "ERPAuthError", "ERPError", "ERPPermissionError", "ERPSession", "UserProfile",
           "create_adapter"]


def create_adapter(settings: Settings, **kwargs) -> ERPAdapter:
    if settings.erp_type == "erpnext":
        from .erpnext import ERPNextAdapter
        return ERPNextAdapter(settings.erp_base_url, **kwargs)
    raise ValueError(f"Unsupported ERP_TYPE '{settings.erp_type}'. Available: erpnext")
