"""Run the app locally against the simulated ERPNext used in tests, with a canned AI reply.

    python scripts/demo_server.py      # then open http://127.0.0.1:8765  (boss@example.com / boss-pass)

Useful for trying the UI without a real ERPNext site or an Anthropic key.
"""
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from app.adapters.erpnext import ERPNextAdapter  # noqa: E402
from app.agent import Assistant  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.storage import Storage  # noqa: E402
from tests.conftest import FakeClaude, text_response, tool_response  # noqa: E402
from tests.fake_erpnext import create_fake_erpnext  # noqa: E402

fake = create_fake_erpnext()
settings = Settings(erp_type="erpnext", erp_base_url="http://erp.test", anthropic_api_key="demo", cookie_secure=False)
adapter = ERPNextAdapter("http://erp.test", transport_factory=lambda: httpx.ASGITransport(app=fake))
storage = Storage(pathlib.Path(tempfile.mkdtemp()))
script = [tool_response("list_records", {"entity": "Sales Invoice", "fields": ["name", "customer", "base_grand_total"]}),
          text_response("(Demo mode: canned answer.) Found **7** sales invoices; download the data below.")] * 50
app = create_app(settings, adapter, storage, Assistant(settings, adapter, storage, client=FakeClaude(script)))

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8765)
