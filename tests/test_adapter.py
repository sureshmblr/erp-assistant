import httpx
import pytest

from app.adapters import ERPAuthError, ERPPermissionError
from app.adapters.erpnext import ERPNextAdapter
from tests.fake_erpnext import create_fake_erpnext


@pytest.fixture
def adapter():
    fake = create_fake_erpnext()
    return ERPNextAdapter("http://erp.test", transport_factory=lambda: httpx.ASGITransport(app=fake))


async def test_login_roles_and_reads(adapter):
    s = await adapter.login("sales@example.com", "sales-pass")
    assert s.profile.roles == ["Employee", "Sales User"]
    rows = await adapter.list_records(s, "Sales Invoice", fields=["name", "base_grand_total"],
                                      filters=[["base_grand_total", ">=", 500],
                                               ["posting_date", "<=", "2026-11-07"]], limit=50)
    assert [r["name"] for r in rows] == ["SINV-0005", "SINV-0006", "SINV-0007"]
    assert await adapter.count(s, "Sales Invoice") == 15
    doc = await adapter.get_record(s, "Quotation", "QN-0001")
    assert len(doc["items"]) == 2
    meta = await adapter.describe(s, "Quotation")
    assert any(f["name"] == "custom_probability" for f in meta["fields"])
    rep = await adapter.run_report(s, "Accounts Receivable", {"company": "Demo"})
    assert rep["rows"][0] == {"customer": "Cust 1", "outstanding": 100.0}
    assert adapter.record_url("Sales Invoice", "SINV-0001") == "http://erp.test/app/sales-invoice/SINV-0001"
    await adapter.logout(s)


async def test_list_all_pages(adapter):
    s = await adapter.login("sales@example.com", "sales-pass")
    rows = await adapter.list_all(s, "Sales Invoice", fields=["name"], page_size=3)
    assert len(rows) == 15


async def test_permission_and_auth_errors(adapter):
    with pytest.raises(ERPAuthError):
        await adapter.login("sales@example.com", "bad")
    s = await adapter.login("sales@example.com", "sales-pass")
    with pytest.raises(ERPPermissionError):
        await adapter.list_records(s, "Salary Slip")


async def test_users_do_not_share_cookies(adapter):
    a = await adapter.login("sales@example.com", "sales-pass")
    b = await adapter.login("hr@example.com", "hr-pass")
    assert (await adapter.list_records(b, "Salary Slip"))[0]["name"] == "SAL-1"
    with pytest.raises(ERPPermissionError):
        await adapter.list_records(a, "Salary Slip")


async def test_long_queries_use_post(adapter):
    """Big 'in' filters must not hit the 4094-byte request-line limit (allocation report bug)."""
    s = await adapter.login("sales@example.com", "sales-pass")
    names = ["SINV-0005", "SINV-0006"] + [f"ITEM-CODE-{i:05d}" for i in range(400)]
    filters = [["name", "in", names]]
    rows = await adapter.list_records(s, "Sales Invoice", fields=["name"], filters=filters, limit=50)
    assert [r["name"] for r in rows] == ["SINV-0005", "SINV-0006"]
    assert len(await adapter.list_all(s, "Sales Invoice", fields=["name"], filters=filters, page_size=1)) == 2
    assert await adapter.count(s, "Sales Invoice", filters=filters) == 2
    with pytest.raises(ERPPermissionError):
        await adapter.list_records(s, "Salary Slip", filters=filters)
