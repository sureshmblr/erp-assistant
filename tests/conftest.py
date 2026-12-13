import io
from types import SimpleNamespace

import httpx
import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.adapters.erpnext import ERPNextAdapter
from app.agent import Assistant
from app.config import Settings
from app.main import create_app
from app.storage import Storage
from tests.fake_erpnext import create_fake_erpnext


class Block(SimpleNamespace):
    def model_dump(self, **_):
        return {k: v for k, v in self.__dict__.items()}


class FakeClaude:
    """Returns scripted responses; records every request."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.router_requests = []
        self.router_reply = "standard"   # text, or an Exception to raise
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kwargs):
        if isinstance(kwargs.get("system"), str) and kwargs["system"].startswith("You route"):
            self.router_requests.append(kwargs)
            if isinstance(self.router_reply, Exception):
                raise self.router_reply
            return text_response(self.router_reply)
        self.requests.append(kwargs)
        # snapshot messages: the agent mutates the same list later
        kwargs["messages"] = [dict(m) for m in kwargs["messages"]]
        step = self.script.pop(0)
        return step(kwargs) if callable(step) else step


def text_response(text):
    return SimpleNamespace(stop_reason="end_turn", content=[Block(type="text", text=text)])


def tool_response(name, args, tid="tu_1"):
    return SimpleNamespace(stop_reason="tool_use",
                           content=[Block(type="tool_use", id=tid, name=name, input=args)])


@pytest.fixture
def fake_erp():
    return create_fake_erpnext()


@pytest.fixture
def make_client(tmp_path, fake_erp):
    opened = []

    def _make(script=()):
        settings = Settings(erp_type="erpnext", erp_base_url="http://erp.test", anthropic_api_key="test",
                            cookie_secure=False)
        adapter = ERPNextAdapter("http://erp.test", transport_factory=lambda: httpx.ASGITransport(app=fake_erp))
        storage = Storage(tmp_path / "data")
        claude = FakeClaude(script)
        assistant = Assistant(settings, adapter, storage, client=claude)
        app = create_app(settings, adapter, storage, assistant)
        client = TestClient(app)
        client.__enter__()  # one event loop for the client's lifetime
        opened.append(client)
        client.claude = claude
        client.storage = storage
        return client
    yield _make
    for c in opened:
        c.__exit__(None, None, None)


def login(client, user="sales@example.com", pwd="sales-pass"):
    r = client.post("/api/login", json={"username": user, "password": pwd})
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    return r.json()


def contacts_bytes():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Index"
    ws.append(["REGION", "Category_L1", "Category_L2", "Category_L3"])
    ws.append(["Absen", "AV Display", "Pro- AV Products", "Audio Visual- AV"])
    ws.append(["Crestron", "Audio Visual- AV", None, None])
    d = wb.create_sheet("Data to share stock")
    cats = ["Audio Visual- AV", "Pro- AV Products", "Education-EDU", "AV Display", "Unified Communication- UC",
            "Unified Communication- UC- Logitech", "ETS Products"]
    d.append(["SLNO", "TEAM", "Country", "Account Manager", "Date", "Company Name", "Contact Name", "Designation",
              "Email ID"] + cats)
    d.append([1, "TEAM2", "Saudi", "SA", None, "SMS", "Nadhir", "DM", "nd@sms.example", "x", "x", None, "x"])
    d.append([2, "TEAM2", "Saudi", "VM", None, "4Front", "Sabarish", "SM", "sab@4f.example", "x", "x", None, "x"])
    d.append([3, "TEAM6", "Qatar", "VM", None, "Blink", "Rajesh", "DE", "raj@blink.example", "x"])
    d.append([3, "TEAM6", "Qatar", "VM", None, "Blink", "Rajesh", "DE", "raj@blink.example", "x"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def targets_bytes():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DATA"
    ws.append(["Team", "Type", "PM", "CH", "Country", "Brand", "Month", "Quarter", "Target (USD)", "Margin Rate",
               "Margin Value (USD)"])
    ws.append(["TEAM1", "CH", "VP", "MR", "UAE", "Crestron", "NOV", "Q4", 1000, 0.2, 200])
    ws.append(["TEAM1", "CH", "VP", "MR", "UAE", "Crestron", "DEC", "Q4", 5000, 0.2, 1000])
    ws.append(["TEAM2", "CH", "SC", "SA", "UAE", "SMART", "NOV", "Q4", 400, 0.15, 60])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def team_ref_bytes():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "TEAM"
    ws.append(["MR", "MIDHUN", "TEAM1"])
    ws.append(["SA", "SALEH", "TEAM2"])
    wh = wb.create_sheet("WAREHOUSE")
    wh.append(["Stores - A", "GENERAL"])
    wh.append(["T1-7SEAS - A", "TEAM1"])
    wh.append(["DEMO-FZCO - A", "NOT IN USE"])
    pm = wb.create_sheet("PM")
    pm.append(["Brand", "Product Manager"])
    pm.append(["Crestron", "Vikesh- VP"])
    pm.append(["SMART", "Sandeep- SC"])
    pm.append(["Absen", "Ali- AL"])
    pm.append(["Ribbon", "Jagadeesh- JC"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
