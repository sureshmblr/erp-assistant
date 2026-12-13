"""Registry of fixed reports. Add new report classes here."""
from __future__ import annotations

from .base import FixedReport, ReportContext, ReportOutput
from .allocation import AllocationReport
from .dashboard import DashboardReport
from .pipeline import PipelineReport
from .sales_performance import SalesPerformanceReport
from .stock_ageing import StockAgeingReport
from .stock_offer import StockOfferReport

REPORTS: dict[str, FixedReport] = {r.id: r for r in [PipelineReport(), StockAgeingReport(), AllocationReport(), SalesPerformanceReport(), DashboardReport(), StockOfferReport()]}


def available_reports(roles: list[str], is_admin: bool, erp_type: str) -> list[FixedReport]:
    return [r for r in REPORTS.values() if erp_type in r.erp_types and r.allowed(roles, is_admin)]


__all__ = ["REPORTS", "FixedReport", "ReportContext", "ReportOutput", "available_reports"]
