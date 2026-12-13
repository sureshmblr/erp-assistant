from tests.conftest import login, text_response


def ask(c, msg="hi", cid=None):
    r = c.post("/api/chat", json={"message": msg, "conversation_id": cid})
    assert r.status_code == 200, r.text
    return r.json()


def test_simple_question_uses_haiku_without_fallbacks(make_client):
    c = make_client([text_response("ok")])
    c.claude.router_reply = "simple"
    login(c)
    body = ask(c, "stock of item P-1")
    req = c.claude.requests[0]
    assert req["model"] == "claude-haiku-5-5"
    assert req["output_config"] == {"effort": "low"}
    assert "fallbacks" not in req
    assert body["model"] == {"tier": "simple", "id": "claude-haiku-5-5", "name": "Haiku"}
    router = c.claude.router_requests[0]
    assert router["model"] == "claude-haiku-5-5" and "stock of item P-1" in router["messages"][0]["content"]


def test_standard_and_complex_tiers(make_client):
    c = make_client([text_response("a"), text_response("b")])
    login(c)
    first = ask(c, "sales by team this month")
    assert c.claude.requests[0]["model"] == "claude-sonnet-5-5"
    assert c.claude.requests[0]["fallbacks"] == "default"
    c.claude.router_reply = "Complex."
    ask(c, "why did margin drop vs last quarter?", first["conversation_id"])
    req = c.claude.requests[1]
    assert req["model"] == "claude-opus-5-5" and req["output_config"] == {"effort": "high"}
    # follow-up classification sees the previous question for context
    assert "sales by team this month" in c.claude.router_requests[1]["messages"][0]["content"]


def test_router_failure_falls_back_to_standard(make_client):
    c = make_client([text_response("ok")])
    c.claude.router_reply = RuntimeError("haiku down")
    login(c)
    body = ask(c)
    assert body["model"]["tier"] == "standard"
    assert c.claude.requests[0]["model"] == "claude-sonnet-5-5"


def test_max_tier_and_disable(make_client, monkeypatch):
    monkeypatch.setenv("ROUTER_MAX_TIER", "standard")
    c = make_client([text_response("ok")])
    c.claude.router_reply = "complex"
    login(c)
    assert ask(c)["model"]["id"] == "claude-sonnet-5-5"

    monkeypatch.setenv("ROUTER_ENABLED", "false")
    c2 = make_client([text_response("ok")])
    login(c2)
    assert ask(c2)["model"]["tier"] == "standard"
    assert c2.claude.router_requests == []
