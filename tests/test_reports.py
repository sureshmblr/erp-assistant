import io

import openpyxl
import pytest

from tests.conftest import contacts_bytes, login, targets_bytes, team_ref_bytes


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


def test_allocation_mea(admin):
    body, wb = run(admin, "allocation", region="MEA")
    assert wb.sheetnames[0] == "MEA Allocation_ALL"
    assert {"TEAM TEAM1", "TEAM TEAM2", "PM Vikesh- VP", "PM Ali- AL"} <= set(wb.sheetnames)
    rows = {r["SO Number"]: r for r in table(wb["MEA Allocation_ALL"])}
    assert set(rows) == {"SO-1", "SO-2", "SO-3"}           # internal customer excluded, completed not open
    so1, so2, so3 = rows["SO-1"], rows["SO-2"], rows["SO-3"]
    # SO-1 (TEAM1) is first by submission time and picks its team warehouse first
    assert so1["Ready to deliver"] == 4 and so1["Bal to deliver"] == 0
    assert so1["Warehouse & Qty"] == "T1-7SEAS - A: 3, Stores - A: 1"
    assert so1["Available Qty"] == 8 and so1["New Available Qty"] == 4
    assert so1["Invoiceable Value"] == 2000
    # SO-2 gets the remaining 4 of 5 and 1 from the incoming PO
    assert so2["Ready to deliver"] == 4 and so2["Bal to deliver"] == 1
    assert so2["Allocation against GRN"] == 1 and so2["Backlog Value"] == 520
    assert so2["PO ref"] == "2026-11-05 PO-1 Crestron Inc (To Receive and Bill)"
    assert so2["Total Available Qty"] == 8 and so2["Total OPEN yet to Deliver"] == 9
    assert so2["Net Stock1"] == -1 and so2["Total to take GRN"] == 8 and so2["Net Stock2"] == 7
    # Draft is shown but not allocated
    assert so3["Ready to deliver"] == 0 and so3["Status"] == "Draft"
    ws = wb["MEA Allocation_ALL"]
    colours = {ws.cell(row=i, column=7).value: ws.cell(row=i, column=1).fill.fgColor.rgb for i in range(4, 7)}
    assert colours["SO-1"].endswith("C6EFCE") and colours["SO-2"].endswith("FFEB9C") and colours["SO-3"].endswith("F8CBAD")
    assert "/3.67" in str(ws.cell(row=1, column=31).value)
    assert "Invoiceable now 4,080.00" in body["summary"]


def test_allocation_india(admin):
    _, wb = run(admin, "allocation", region="India")
    rows = table(wb["India Allocation_ALL"])
    assert [r["SO Number"] for r in rows] == ["SO-5"]
    assert rows[0]["Ready to deliver"] == 2 and rows[0]["Warehouse & Qty"] == "Stores - INDIA: 2"


def upload_targets(c):
    r = c.post("/api/refdata/targets", files={"file": ("PM_CH_REF_DATA.xlsx", targets_bytes(), "application/octet-stream")})
    assert r.status_code == 200


def test_sales_performance_margins(admin):
    upload_targets(admin)
    body, wb = run(admin, "sales_performance", mode="MEA", from_date="2026-01-01", to_date="2026-11-30")
    assert wb.sheetnames[:7] == ["Sales_Invoice_With_Margin", "BY_TEAM", "BY_SALESPERSON", "BY_BRAND", "BY_PM",
                                 "BY_PM_BRAND_SP_TEAM", "MONTHLY"]
    rows = {r["Sales Invoice"]: r for r in table(wb["Sales_Invoice_With_Margin"])}
    assert set(rows) == {f"SINV-{i:04d}" for i in range(1, 11)}   # internal, India, Internal SP, JC, draft out
    assert rows["SINV-0001"]["Margin %"] == 20 and rows["SINV-0001"]["Margin source"] == "invoice"
    assert rows["SINV-0008"]["Margin %"] == 10                      # old quote without margin: avg 20 / 2
    assert rows["SINV-0008"]["_Linked_Quote_Ref"] == "QN-0003"
    assert rows["SINV-0009"]["Margin %"] == 15                      # quote 18%, SMART shipping 10% -> 13%
    assert "SMART" in rows["SINV-0009"]["Margin source"]
    assert rows["SINV-0010"]["Margin %"] == 13                      # Qatar customs 8% capped at 5%
    assert rows["SINV-0001"]["CH"] == "MR" and rows["SINV-0001"]["TEAM"] == "TEAM1"
    assert rows["SINV-0002"]["Net_Amount_USD"] == round(200 / 3.67, 2)
    ws = wb["Sales_Invoice_With_Margin"]
    assert str(ws["P2"].value).startswith("=IFERROR(Q2/O2")
    team = {r["TEAM"]: r for r in table(wb["BY_TEAM"])}
    assert team["TEAM1"]["Target Revenue USD"] == 1000              # DEC target outside the period
    assert team["TEAM1"]["% Revenue achievement"] == round(3800 / 3.67 / 1000 * 100, 1)
    assert "margin USD 222.07" in body["summary"]
    assert "net USD 1,335.15" in body["summary"]


def test_sales_performance_jc_only(admin):
    _, wb = run(admin, "sales_performance", mode="JC only", from_date="2026-01-01", to_date="2026-11-30")
    rows = table(wb["Sales_Invoice_With_Margin"])
    assert [r["Sales Invoice"] for r in rows] == ["SINV-0014"]
    assert rows[0]["Net_Amount_USD"] == 100 and rows[0]["Margin Value USD"] == 30


def test_dashboard(admin):
    from datetime import date
    upload_targets(admin)
    body, wb = run(admin, "dashboard", year="2026")
    assert wb.sheetnames[:5] == ["Total Achievement", "Team Achievement", "Total Brand Achievement",
                                 "BRAND Achievement", "PM wise"]
    total = {r["Month"]: r for r in table(wb["Total Achievement"])}
    nov = total["NOV"]
    assert nov["Invoiced"] == round(4900 / 3.67, 2) and nov["Margin"] == round(815 / 3.67, 2)
    assert nov["Order Booked"] == round(5120 / 3.67, 2)          # SO-1 + SO-2; draft, internal and India out
    assert nov["TARGET Revenue"] == 1400 and nov["TARGET Margin"] == 260
    assert nov["% TR- Achievement"] == round(4900 / 3.67 / 1400 * 100, 1)
    assert total["DEC"]["Pipeline"] == round(2500 / 3.67, 2)     # QN-0001: open, 75%, closes in December
    assert total["JAN"]["Pipeline"] == round(999 / 3.67, 2)
    if date.today().year == 2026:
        cur = total[["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"][date.today().month - 1]]
        assert cur["Invoiceable"] == round(4080 / 3.67, 2)
        assert "Current Month" in wb.sheetnames
    teams = {(r["TEAM"], r["Month"]): r for r in table(wb["Team Achievement"])}
    assert teams[("TEAM1", "NOV")]["TARGET Revenue"] == 1000
    assert teams[("TEAM1", "NOV")]["Invoiced"] == round(3800 / 3.67, 2)
    brands = {(r["Brand"], r["TEAM"], r["Month"]) for r in table(wb["BRAND Achievement"])}
    assert ("Crestron", "TEAM1", "NOV") in brands
    assert "invoiced 1,335" in body["summary"]


def test_stock_offer(admin):
    r = admin.post("/api/refdata/stock_contacts", files={"file": ("SHRSTCK.xlsx", contacts_bytes(), "application/octet-stream")})
    assert r.status_code == 200
    body, wb = run(admin, "stock_offer")
    av = table(wb["Audio Visual- AV"])
    # P-1 is fully allocated to SO-1/SO-2, so only Absen P-2 (10 free in Stores - A) is offered
    assert [(x["Part number"], x["Warehouse location"], x["Free qty"]) for x in av] == [("AB-P2", "Stores - A", 10)]
    assert table(wb["AV Display"])[0]["Brand"] == "Absen"
    assert table(wb["Education-EDU"]) == []
    rec = {x["Category"]: x for x in table(wb["Recipients by category"])}
    assert rec["Audio Visual- AV"]["Contacts"] == 3
    assert rec["AV Display"]["BCC (copy into the mail)"] == "nd@sms.example; sab@4f.example"
    groups = table(wb["Mail groups (BCC)"])
    assert len(groups) == 2 and groups[0]["Contacts"] == 2       # same permissions share one mail
    assert groups[1]["BCC only"] == "raj@blink.example"          # duplicate row collapsed
    assert "3 contacts in 2 BCC mail groups" in body["summary"]
