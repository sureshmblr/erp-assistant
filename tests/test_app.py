import io
import json

import openpyxl

from tests.conftest import login, team_ref_bytes, text_response, tool_response


def test_login_and_profile(make_client):
    c = make_client()
    me = login(c)
    assert me["user_id"] == "sales@example.com"
    assert me["full_name"] == "Sara Sales"
    assert "Sales User" in me["roles"] and "All" not in me["roles"]
    assert me["is_admin"] is False
    assert "Sales" in me["profiles"]
    assert [r["id"] for r in me["reports"]] == ["pipeline"]
    assert c.get("/api/me").status_code == 200


def test_session_cookie_flags(make_client):
    c = make_client()
    r = c.post("/api/login", json={"username": "sales@example.com", "password": "sales-pass"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert "sales-pass" not in r.text


def test_wrong_password(make_client):
    c = make_client()
    r = c.post("/api/login", json={"username": "sales@example.com", "password": "nope"})
    assert r.status_code == 401
    assert c.get("/api/me").status_code == 401


def test_login_rate_limit(make_client):
    c = make_client()
    for _ in range(5):
        c.post("/api/login", json={"username": "sales@example.com", "password": "nope"})
    r = c.post("/api/login", json={"username": "sales@example.com", "password": "sales-pass"})
    assert r.status_code == 429


def test_csrf_required(make_client):
    c = make_client()
    login(c)
    del c.headers["X-CSRF-Token"]
    assert c.post("/api/saved", json={"title": "t", "question": "q"}).status_code == 403


def test_admin_detection_and_hr_has_no_reports(make_client):
    c = make_client()
    assert login(c, "boss@example.com", "boss-pass")["is_admin"] is True
    c2 = make_client()
    me = login(c2, "hr@example.com", "hr-pass")
    assert me["reports"] == [] and "HR" in me["profiles"]


def test_pipeline_report(make_client):
    admin = make_client()
    login(admin, "boss@example.com", "boss-pass")
    r = admin.post("/api/refdata/team_ref",
                   files={"file": ("TEAM_REF.xlsx", team_ref_bytes(),
                                   "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert r.status_code == 200, r.text

    c = make_client()
    c.storage = admin.storage
    login(c)
    r = c.post("/api/reports/pipeline/run", json={"params": {"from_date": "2026-01-01"}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert "4 quotations" in body["summary"]
    assert any("custom_project" in w for w in body["warnings"])  # unmapped field reported, not fatal
    f = c.get(f"/api/files/{body['file']['id']}")
    assert f.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(f.content))
    assert wb.sheetnames[:5] == ["Index", "75%", "50%", "10%", "All"]

    ws = wb["75%"]
    headers = [c.value for c in ws[3]]
    assert headers[12] == "Net Amount (Company Currency) (Quotation Item)"
    assert ws["M2"].value.startswith("=SUBTOTAL(9,M4:M")
    assert "/3.67" in ws["L2"].value
    rows = [[c.value for c in r] for r in ws.iter_rows(min_row=4)]
    # only QN-0001 is open at 75% from 2026 (QN-0003 is Ordered, QN-0000 is 2025)
    assert {r[3] for r in rows} == {"QN-0001"}
    assert len(rows) == 2
    first = dict(zip(headers, rows[0]))
    assert first["TEAM"] == "TEAM1"
    assert first["Sales person"] == "MIDHUN"
    assert first["Probabilities"] == 75
    assert first["Month of Expected closing date"] == "2026-12"
    assert "<p>" not in first["Description"]
    pms = {dict(zip(headers, r))["Brand"]: dict(zip(headers, r))["Product Manager"] for r in rows}
    assert pms["Crestron"] == "Vikesh- VP"

    all_rows = list(wb["All"].iter_rows(min_row=4, values_only=True))
    assert {r[3] for r in all_rows} == {"QN-0001", "QN-0002", "QN-0004"}

    idx = [list(r)[:4] for r in wb["Index"].iter_rows(values_only=True)]
    assert ["TEAM1", "2026-01", 1, 2500] in idx
    assert ["TEAM2", "2026-02", 1, 600] in idx


def test_pipeline_report_blocked_for_hr(make_client):
    c = make_client()
    login(c, "hr@example.com", "hr-pass")
    assert c.post("/api/reports/pipeline/run", json={"params": {}}).status_code == 404


def test_refdata_admin_only(make_client):
    c = make_client()
    login(c)
    r = c.post("/api/refdata/team_ref", files={"file": ("x.xlsx", team_ref_bytes(), "application/octet-stream")})
    assert r.status_code == 403


def test_saved_questions_and_uploads(make_client):
    c = make_client()
    login(c)
    qid = c.post("/api/saved", json={"title": "Open quotes", "question": "List my open quotes"}).json()["id"]
    assert c.get("/api/saved").json()[0]["title"] == "Open quotes"
    assert c.delete(f"/api/saved/{qid}").status_code == 200
    assert c.post("/api/uploads", files={"file": ("a.txt", b"hello", "text/plain")}).status_code == 400
    up = c.post("/api/uploads", files={"file": ("targets.xlsx", team_ref_bytes(), "application/octet-stream")})
    assert up.status_code == 200
    assert c.get("/api/uploads").json()[0]["filename"] == "targets.xlsx"
    # other users can't see it
    c2 = make_client()
    c2.storage = c.storage
    login(c2, "boss@example.com", "boss-pass")
    assert c2.get("/api/uploads").json() == []


def test_chat_reads_user_upload(make_client):
    c = make_client()
    login(c)
    uid = c.post("/api/uploads", files={"file": ("ref.xlsx", team_ref_bytes(), "application/octet-stream")}).json()["id"]
    c.claude.script.extend([tool_response("read_upload", {"upload_id": uid, "sheet": "PM"}),
                            text_response("ok")])
    assert c.post("/api/chat", json={"message": "read my file"}).status_code == 200
    res = json.loads(c.claude.requests[1]["messages"][-1]["content"][0]["content"])
    assert res["sheet"] == "PM" and res["columns"] == ["Brand", "Product Manager"]
    assert res["rows"][0] == ["Crestron", "Vikesh- VP"]


def test_chat_uses_tools_with_user_permissions(make_client):
    script = [
        tool_response("list_records", {"entity": "Sales Invoice", "fields": ["name", "customer", "base_grand_total"],
                                       "limit": 10}),
        lambda req: text_response("Found 7 invoices."),
    ]
    c = make_client(script)
    login(c)
    r = c.post("/api/chat", json={"message": "show recent invoices"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reply"] == "Found 7 invoices."
    assert body["attachments"] and body["attachments"][0]["filename"].startswith("Sales_Invoice")
    assert "10 rows" in body["attachments"][0]["label"]
    second = c.claude.requests[1]
    tool_result = second["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and tool_result["is_error"] is False
    assert json.loads(tool_result["content"])["count"] == 10
    # system prompt is role-aware and read-only
    system = second["system"][0]["text"]
    assert "Sara Sales" in system and "READ-ONLY" in system and "pipeline" in system
    assert second["model"] == "claude-sonnet-5-5"
    assert second["cache_control"] == {"type": "ephemeral"}
    assert second["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert second["thinking"] == {"type": "adaptive"}
    # follow-up keeps the conversation
    c.claude.script.append(text_response("Sure."))
    r2 = c.post("/api/chat", json={"message": "thanks", "conversation_id": body["conversation_id"]})
    assert r2.json()["conversation_id"] == body["conversation_id"]
    assert len(c.claude.requests[2]["messages"]) == 5


def test_chat_permission_error_is_reported_to_model(make_client):
    script = [tool_response("list_records", {"entity": "Salary Slip"}), text_response("No access.")]
    c = make_client(script)
    login(c)
    r = c.post("/api/chat", json={"message": "salaries?"})
    assert r.status_code == 200
    res = c.claude.requests[1]["messages"][-1]["content"][0]
    assert res["is_error"] is True and "permission" in res["content"].lower()


def test_session_expiry_returns_401(make_client, fake_erp):
    script = [tool_response("count_records", {"entity": "Quotation"})]
    c = make_client(script)
    login(c)
    fake_erp.state.sessions.clear()  # ERPNext session expired
    r = c.post("/api/chat", json={"message": "count quotes"})
    assert r.status_code == 401
    assert c.get("/api/me").status_code == 401


def test_chat_failure_keeps_history_valid(make_client):
    def boom(req):
        raise RuntimeError("api down")
    c = make_client([boom])
    login(c)
    r = c.post("/api/chat", json={"message": "hi"})
    assert r.status_code == 502
    s = next(iter(c.app.state.sessions._sessions.values()))
    assert all(len(v) == 0 for v in s.conversations.values())


def test_static_and_security_headers(make_client):
    c = make_client()
    r = c.get("/")
    assert r.status_code == 200 and "ERP Assistant" in r.text
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert c.get("/static/app.js").status_code == 200
