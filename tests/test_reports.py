import io

import openpyxl
import pytest

from tests.conftest import login, team_ref_bytes


@pytest.fixture
def admin(make_client):
    c = make_client()
    login(c, "boss@example.com", "boss-pass")
    r = c.post("/api/refdata/team_ref", files={"file": ("TEAM_REF.xlsx", team_ref_bytes(), "application/octet-stream")})
    assert r.status_code == 200
    return c


def run(c, report_id, **params):
    r = c.post(f"/api/reports/{report_id}/run", json={"params": params})
    assert r.status_code == 200, r.text
    body = r.json()
    wb = openpyxl.load_workbook(io.BytesIO(c.get(f"/api/files/{body['file']['id']}").content))
    return body, wb


def table(ws):
    """Rows (as dicts) of a data sheet laid out with subtotals in row 2 and headers in row 3."""
    headers = [c.value for c in ws[3]]
    return [dict(zip(headers, r)) for r in ws.iter_rows(min_row=4, values_only=True) if any(v is not None for v in r)]


def test_stock_ageing_mea(admin):
    body, wb = run(admin, "stock_ageing", region="MEA")
    assert wb.sheetnames[:7] == ["Stock Report", "Company Ageing", "Team Ageing", "Warehouse Ageing",
                                 "Reserved Qty", "WH_FREE_Stock", "Brand Ageing Value"]
    rows = {(r["Item code"], r["Type"]): r for r in table(wb["Stock Report"])}
    p1 = rows[("P-1", "Warehouse Stock")]          # DEMO warehouse excluded: 5 + 3
    assert p1["Total Qty"] == 8
    assert p1["> 1 Year- Qty"] == 3 and p1["1-2 M- Qty"] == 3 and p1["No mfg date- Qty"] == 2
    assert p1["Unit price (USD)"] == 100 and p1["> 1 Year- Value"] == 300
    assert p1["Part Number"] == "CR-P1" and p1["Product Manager"] == "Vikesh- VP"
    assert p1["Description"] == "Touch panel"
    res = rows[("P-1", "Reserved stock")]          # SO-1 4 + SO-2 5 (draft & internal customer excluded)
    assert res["Total Qty"] == 8 and res["Backorder"] == 1
    assert res["> 1 Year- Qty"] == 3                # reserved oldest first
    assert rows[("P-1", "Free Stock")]["Total Qty"] == 0
    assert rows[("P-1", "Ordered Stock")]["Total Qty"] == 8    # PO-1 10 - 2 received
    assert rows[("P-2", "Free Stock")]["Total Qty"] == 10
    assert ("P-5", "Warehouse Stock") not in rows   # India stock not in MEA
    ws = wb["Stock Report"]
    assert str(ws.cell(row=2, column=10).value).startswith("=SUBTOTAL(9,")

    free = {r["Item code"]: r for r in table(wb["WH_FREE_Stock"])}
    assert free["P-2"]["TTL_free_stock"] == 500 and free["P-1"]["Free_Stock"] == -1
    team = {(r["TEAM"], r["Item code"], r["Type"]): r["Total Qty"] for r in table(wb["Team Ageing"])}
    assert team[("TEAM1", "P-1", "Warehouse Stock")] == 3 and team[("GENERAL", "P-1", "Warehouse Stock")] == 5
    brands = {r["Brand"]: r for r in table(wb["Brand Ageing Value"])}
    assert brands["Absen"]["Total free stock value (USD)"] == 500
    assert "stock 18 units worth USD 1,300.00" in body["summary"] and "reserved 9 units" in body["summary"]


def test_stock_ageing_india(admin):
    _, wb = run(admin, "stock_ageing", region="India")
    rows = {(r["Item code"], r["Type"]): r for r in table(wb["Stock Report"])}
    assert rows[("P-5", "Warehouse Stock")]["Total Qty"] == 7
    assert rows[("P-5", "Reserved stock")]["Total Qty"] == 2
    assert ("P-1", "Warehouse Stock") not in rows


def test_stock_ageing_not_for_plain_sales_user(make_client):
    c = make_client()
    me = login(c)
    assert "stock_ageing" not in [r["id"] for r in me["reports"]]
