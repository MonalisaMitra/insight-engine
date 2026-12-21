"""The Claude layer and the Insights Agent, tested against a scripted fake Claude (no network, no API key needed)."""
import json
import os
import tempfile
import time

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import agent, llm  # noqa: E402
from app.main import app  # noqa: E402

KEYS = ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY")


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        for _ in range(60):
            cs = c.get("/api/connections").json()["connections"]
            if cs and all(x["status"].get("state") == "ready" for x in cs):
                break
            time.sleep(0.25)
        yield c


@pytest.fixture(autouse=True)
def _fresh_ai_status(monkeypatch):
    for k in KEYS + llm.LEGACY_KEY_VARS + ("ANTHROPIC_BASE_URL", "CLAUDE_MODEL", "CLAUDE_MODEL_FAST", "CLAUDE_MODEL_DEEP", "CLAUDE_MODEL_AGENT", "AI_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    llm.STATUS.update(blocked_until=0.0, blocked_status=None, ok=None, error=None)
    llm._CATALOG.update(at=0, models=[])
    yield
    llm.STATUS.update(blocked_until=0.0, blocked_status=None)


def _msg(text="", uses=None, model="claude-test"):
    content = ([{"type": "text", "text": text}] if text else []) + [
        {"type": "tool_use", "id": f"tu{i}", "name": n, "input": a} for i, (n, a) in enumerate(uses or [])]
    return {"text": text, "tool_uses": [{"id": f"tu{i}", "name": n, "input": a} for i, (n, a) in enumerate(uses or [])],
            "content": content, "stop_reason": "tool_use" if uses else "end_turn", "_model": model}


@pytest.fixture
def fake_claude(monkeypatch):
    """Replaces llm.chat with a scripted Claude and records what it was sent."""
    calls, script = [], {}

    def fake_chat(messages, **kw):
        calls.append({"messages": messages, **kw})
        sysmsg = kw.get("system", "")
        model = kw.get("model") or f"model-for-{kw.get('task', 'chat')}"
        if sysmsg.startswith("You route"):
            return _msg(json.dumps(script.get("route", {"action": "chat"})), model=model)
        if sysmsg.startswith("You write business insights"):
            if script.get("insight_text"):
                return _msg(script["insight_text"], model=model)
            assert kw.get("tool_choice") == {"type": "tool", "name": "submit_insight"}
            return _msg(uses=[("submit_insight", {
                "headline": "Revenue is **up**. Focus on the West.",
                "insights": [{"type": "driver", "title": "West leads", "detail": "West has 33% share.", "value": "33%", "sentiment": "good"},
                             {"type": "risk", "title": "South lags", "detail": "South is lowest.", "sentiment": "bad"}],
                "actions": ["Grow the West."], "watch": ["West concentration."], "next_questions": ["revenue by product in West"]})],
                model=model)
        if "AI analyst" in sysmsg:
            tool_results = [b for m in messages if isinstance(m["content"], list) for b in m["content"] if b.get("type") == "tool_result"]
            if kw.get("tools") and not tool_results:
                return _msg(uses=[("run_analysis", {"question": "revenue by region"})], model=model)
            return _msg("Here is what I found.\n- evidence: " + json.loads(tool_results[0]["content"])["headline"][:40], model=model)
        if "Halsa Insights Agent" in sysmsg:
            done = {b["tool_use_id"] for m in messages if isinstance(m["content"], list) for b in m["content"] if b.get("type") == "tool_result"}
            plan = script.get("agent_plan", [("list_data", {}), ("key_drivers", {"target": "profit"}), ("forecast", {"periods": 3})])
            if len(done) < len(plan):
                n, a = plan[len(done)]
                m = _msg(uses=[(n, a)], model=model)
                m["tool_uses"][0]["id"] = m["content"][0]["id"] = f"step{len(done)}"
                return m
            return _msg(uses=[("submit_brief", {"headline": "Discount is eating profit.", "executive_summary": "Summary.",
                                                "findings": [{"title": "t", "detail": "d", "impact": "high", "category": "profitability"}] * 3,
                                                "decisions": [{"action": "Cap discounts", "why": "evidence", "priority": "now"}] * 2})],
                        model=model)
        return _msg("OK", model=model)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(llm, "chat", fake_chat)
    return calls, script


def _wait(client, jid, timeout=90):
    for _ in range(int(timeout * 4)):
        j = client.get(f"/api/agent/jobs/{jid}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.25)
    raise AssertionError("agent did not finish")


# ------------------------------------------------------------------ Claude layer
def test_ai_off_without_key(client):
    assert client.get("/api/ai/status").json()["enabled"] is False
    r = client.post("/api/ask", json={"question": "total revenue", "session_id": "ai0", "mode": "ai"}).json()
    assert "ai_answer" not in r and r["headline"]
    assert client.post("/api/ai/summary", json={"question": "x", "result": {}}).status_code == 400


def test_claude_defaults(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert llm.enabled() and llm.provider() == "Claude (Anthropic)"
    assert llm.task_model("chat") == "claude-sonnet-5-5" and llm.task_model("fast") == "claude-haiku-5-5"
    assert llm.task_model("agent") == "claude-sonnet-5-5"      # fast enough for the 1-minute budget
    monkeypatch.setenv("CLAUDE_MODEL_AGENT", "claude-opus-5-5")
    assert llm.task_model("agent") == "claude-opus-5-5"
    monkeypatch.setenv("AI_ENABLED", "0")
    assert not llm.enabled()


def test_http_payload_is_anthropic_messages_api(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    sent = {}

    class R:
        status_code = 200
        text = ""

        def json(self):
            return {"model": "claude-sonnet-5-5", "stop_reason": "tool_use", "content": [
                {"type": "text", "text": "Let me check."},
                {"type": "tool_use", "id": "t1", "name": "run_analysis", "input": {"question": "revenue by region"}}]}

    def post(url, headers, json, timeout):
        sent.update(url=url, headers=headers, body=json)
        return R()
    monkeypatch.setattr(llm.httpx, "post", post)
    m = llm.chat([{"role": "user", "content": "hi"}], system="sys", tools=llm.TOOLS)
    assert sent["url"].endswith("/v1/messages") and sent["headers"]["x-api-key"] == "sk-test"
    assert sent["headers"]["anthropic-version"] == "2023-06-01"
    assert sent["body"]["system"] == "sys" and sent["body"]["tools"][0]["input_schema"]["required"] == ["question"]
    assert m["text"] == "Let me check." and m["tool_uses"][0]["input"]["question"] == "revenue by region"


def test_summary_uses_only_engine_facts(client, fake_claude):
    calls, _ = fake_claude
    res = client.post("/api/ask", json={"question": "revenue by region", "session_id": "ai1", "mode": "engine"}).json()
    r = client.post("/api/ai/summary", json={"question": "revenue by region", "result": res}).json()
    assert "Focus on the West" in r["summary"] and r["recommendations"] == ["Grow the West."]
    assert [p["sentiment"] for p in r["insights"]] == ["good", "bad"] and r["risks"] == ["West concentration."]
    sent = calls[-1]["messages"][0]["content"]
    assert "Facts (JSON)" in sent and res["headline"].replace("**", "")[:20] in sent


def test_business_insight_plain_text_fallback(client, fake_claude):
    _, script = fake_claude
    script["insight_text"] = "Plain text, not JSON."
    res = client.post("/api/ask", json={"question": "revenue by region", "session_id": "bi", "mode": "engine"}).json()
    r = client.post("/api/ai/summary", json={"question": "revenue by region", "result": res}).json()
    assert r["summary"] == "Plain text, not JSON." and r["recommendations"] == []


def test_ai_chat_calls_engine_with_tool_use(client, fake_claude):
    calls, _ = fake_claude
    r = client.post("/api/ask", json={"question": "what should I focus on?", "session_id": "ai2", "mode": "ai"}).json()
    assert r["ai_answer"].startswith("Here is what I found")
    assert r["ai_analyses"][0]["question"] == "revenue by region"
    assert r["charts"] or r["table"]
    assert "Table `" in calls[0]["system"]
    second = calls[1]["messages"]
    assert second[-2]["role"] == "assistant" and second[-1]["content"][0]["type"] == "tool_result"


def test_fallback_rewrites_unclear_question(client, fake_claude):
    _, script = fake_claude
    script["route"] = {"action": "analysis", "question": "revenue by region"}
    r = client.post("/api/ask", json={"question": "zzqx blorp gizmo?", "session_id": "ai3"}).json()
    assert any("AI rephrased" in n for n in r["notes"])
    assert r["interpretation"]["intent"] == "breakdown"


def test_engine_mode_never_calls_ai(client, fake_claude):
    calls, _ = fake_claude
    client.post("/api/ask", json={"question": "zzqx blorp gizmo?", "session_id": "ai4", "mode": "engine"})
    assert not calls


def test_deep_mode_uses_deep_model_and_prompt(client, fake_claude):
    calls, _ = fake_claude
    r = client.post("/api/ask", json={"question": "how is the business doing?", "session_id": "deep", "mode": "deep"}).json()
    assert r["ai"]["mode"] == "deep" and r["ai_answer"]
    assert calls[0]["task"] == "deep" and "DEEP ANALYSIS MODE" in calls[0]["system"]


def test_account_errors_pause_ai(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "bad")
    tried = []

    def no_credit(model, *a):
        tried.append(model)
        raise llm.AIError("no credit", 402, model)
    monkeypatch.setattr(llm, "_call", no_credit)
    res = client.post("/api/ask", json={"question": "revenue by region", "session_id": "nc", "mode": "engine"}).json()
    assert client.post("/api/ai/summary", json={"question": "q", "result": res}).status_code == 503
    assert client.post("/api/ai/summary", json={"question": "q", "result": res}).status_code == 503
    assert len(tried) == 1 and client.get("/api/ai/status").json()["blocked"] is True
    r = client.post("/api/ask", json={"question": "what should I focus on?", "session_id": "nc2", "mode": "ai"}).json()
    assert r["headline"] and "ai_answer" not in r
    monkeypatch.setattr(llm, "_call", lambda model, *a: _msg("OK", model=model))
    assert client.get("/api/ai/status?check=true").json()["ok"] is True


def test_missing_model_falls_back_to_next(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("CLAUDE_MODEL", "claude-gone")
    tried = []

    def fake_call(model, *a):
        tried.append(model)
        if model == "claude-gone":
            raise llm.AIError("not found", 404, model)
        return _msg("hi", model=model)
    monkeypatch.setattr(llm, "_call", fake_call)
    assert llm.chat([{"role": "user", "content": "x"}])["_model"] == "claude-sonnet-5-5"
    assert tried[:2] == ["claude-gone", "claude-sonnet-5-5"]


def test_error_messages_are_readable():
    assert "console.anthropic.com" in llm._explain(401, '{"error":{"type":"authentication_error","message":"invalid x-api-key"}}', "m")[0]
    msg, st = llm._explain(400, '{"error":{"type":"invalid_request_error","message":"Your credit balance is too low"}}', "m")
    assert st == 402 and "credit" in msg


# ------------------------------------------------------------------ Insights Agent
def test_agent_with_claude_runs_ml_tools_and_returns_brief(client, fake_claude):
    calls, _ = fake_claude
    r = client.post("/api/agent/run", json={"question": "where are we losing profit?"}).json()
    assert r["ai"] is True
    j = _wait(client, r["job_id"])
    assert j["status"] == "done", j.get("error")
    b = j["result"]
    assert b["headline"] == "Discount is eating profit." and b["mode"] == "claude"
    assert [s["tool"] for s in j["steps"]][:3] == ["list_data", "key_drivers", "forecast"]
    assert any(m["purpose"] for m in b["models"]) and b["charts"]
    assert any("R²" == (m.get("metric")) for m in b["models"])
    tool_results = [blk for m in calls[-1]["messages"] if isinstance(m["content"], list) for blk in m["content"]
                    if blk.get("type") == "tool_result"]
    assert "charts" not in tool_results[1]["content"]            # chart payloads stay out of the prompt
    assert calls[0]["task"] == "agent" and "where are we losing profit?" in calls[0]["messages"][0]["content"]


def test_agent_without_claude_builds_brief_from_ml(client):
    r = client.post("/api/agent/run", json={}).json()
    assert r["ai"] is False
    j = _wait(client, r["job_id"])
    assert j["status"] == "done", j.get("error")
    b = j["result"]
    assert b["mode"] == "built-in" and len(b["findings"]) >= 3 and len(b["decisions"]) >= 2
    assert {s["tool"] for s in j["steps"]} >= {"forecast", "key_drivers", "segment", "detect_anomalies"}


def test_agent_falls_back_when_claude_fails(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")

    def boom(*a, **k):
        raise llm.AIError("Claude rejected the API key (401).", 401)
    monkeypatch.setattr(llm, "chat", boom)
    j = _wait(client, client.post("/api/agent/run", json={}).json()["job_id"])
    assert j["status"] == "done" and j["result"]["mode"] == "built-in" and "401" in j["result"]["notice"]


def test_agent_tool_errors_are_reported_not_fatal(client, fake_claude):
    _, script = fake_claude
    script["agent_plan"] = [("key_drivers", {"target": "no_such_column_xyz", "table": "marketing_spend"}),
                            ("unknown_tool", {})]
    j = _wait(client, client.post("/api/agent/run", json={}).json()["job_id"])
    assert j["status"] == "done"
    assert j["steps"][1]["state"] == "error"


def test_unknown_agent_job_is_404(client):
    assert client.get("/api/agent/jobs/nope").status_code == 404
    assert agent.get("nope") is None


# ------------------------------------------------------------------ connectors
def test_wizard_shows_ten_connectors_with_logos(client):
    types = client.get("/api/source-types").json()["types"]
    shown = [t for t in types if not t["hidden"]]
    assert [t["id"] for t in shown] == ["salesforce", "sf_data_cloud", "tableau", "powerbi", "excel", "csv", "oracle",
                                        "sap_hana", "mssql", "snowflake"]
    assert all(t["logo"] for t in shown)
    assert any(t["id"] == "sqlite" and t["hidden"] for t in types)     # saved demo connection keeps working


def test_connector_list_is_configurable(monkeypatch):
    from app import sources
    monkeypatch.setenv("IE_CONNECTORS", "excel,csv,nope,powerbi")
    assert sources.visible_ids() == ["excel", "csv", "powerbi"]


def test_sap_hana_url_and_powerbi_needs_credentials():
    from app import powerbi, sources
    url, _ = sources.db_url("sap_hana", {"host": "h.hanacloud.ondemand.com", "username": "u", "password": "p"})
    assert url.drivername == "hana+hdbcli" and url.port == 443 and url.query["encrypt"] == "true"
    with pytest.raises(ValueError, match="Tenant ID"):
        powerbi.list_objects({"auth_mode": "Service principal"})


def test_powerbi_dax_columns_are_cleaned(monkeypatch):
    from app import powerbi

    class R:
        status_code = 200

        def json(self):
            return {"results": [{"tables": [{"rows": [{"Sales[Amount]": 10, "Sales[Region]": "West"}]}]}]}
    monkeypatch.setattr(powerbi.httpx, "post", lambda *a, **k: R())
    cl = powerbi.Client.__new__(powerbi.Client)
    cl.h = {}
    df = cl.dax("g", "d", "EVALUATE 'Sales'")
    assert list(df.columns) == ["Amount", "Region"]


def test_claude_key_in_old_variable_name_is_used(monkeypatch):
    monkeypatch.setenv("AI_API_KEY", "ollama-key")
    assert not llm.enabled()                       # an old non-Claude key doesn't switch Claude on
    monkeypatch.setenv("AI_API_KEY", "sk-ant-api03-test")
    assert llm.enabled() and llm._headers()["x-api-key"] == "sk-ant-api03-test"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-preferred")
    assert llm._headers()["x-api-key"] == "sk-ant-api03-preferred"


def test_cut_off_json_reply_never_reaches_the_user(client, fake_claude):
    _, script = fake_claude
    script["insight_text"] = ('{"summary": "Sales have more than doubled \\u2013 to 690.2K.", '
                              '"recommendations": ["Plan stock ahead of November."], "risks": ["Nov')
    res = client.post("/api/ask", json={"question": "sales trend", "session_id": "cut", "mode": "engine"}).json()
    r = client.post("/api/ai/summary", json={"question": "sales trend", "result": res}).json()
    assert r["summary"] == "Sales have more than doubled – to 690.2K." and r["recommendations"] == ["Plan stock ahead of November."]
    assert "{" not in r["summary"]


# ------------------------------------------------------------------ time limits
def test_no_temperature_sent_by_default(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    sent = {}

    class R:
        status_code = 200
        text = ""

        def json(self):
            return {"content": [{"type": "text", "text": "ok"}], "model": "m"}

    def post(url, headers, json, timeout):
        sent.update(json)
        return R()
    monkeypatch.setattr(llm.httpx, "post", post)
    llm.chat([{"role": "user", "content": "x"}])
    assert "temperature" not in sent


def test_deadline_stops_slow_claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")

    def slow(url, headers, json, timeout):
        assert timeout <= 6
        raise llm.httpx.ReadTimeout("slow")
    monkeypatch.setattr(llm.httpx, "post", slow)
    t0 = time.time()
    with pytest.raises(llm.AIError) as e:
        llm.chat([{"role": "user", "content": "x"}], deadline=time.time() + 6)
    assert e.value.status == 408 and time.time() - t0 < 8


def test_agent_finishes_within_a_minute_even_if_claude_stalls(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(agent, "BUDGET", 6)

    def stall(messages, **kw):
        if kw.get("deadline") and kw["deadline"] - time.time() < 4:
            raise llm.AIError("Claude didn't answer in time.", 408)
        time.sleep(1)
        return _msg(uses=[("data_health", {})])
    monkeypatch.setattr(llm, "chat", stall)
    t0 = time.time()
    j = _wait(client, client.post("/api/agent/run", json={}).json()["job_id"])
    assert j["status"] == "done" and j["result"]["mode"] == "built-in" and "minute" in j["result"]["notice"]
    assert time.time() - t0 < 40


def test_slow_model_is_skipped_not_waited_for(client, monkeypatch):
    """A model that can't finish in time is left out of the brief and keeps computing in the background."""
    from app.analytics import ml as _ml
    real = _ml.segments

    def slow_segments(*a, **k):
        time.sleep(4)
        return real(*a, **k)
    monkeypatch.setattr(_ml, "segments", slow_segments)
    monkeypatch.setattr(agent, "BUDGET", 2)
    from app.analytics import predict as _p
    _p._CACHE.clear()
    t0 = time.time()
    j = _wait(client, client.post("/api/agent/run", json={}).json()["job_id"])
    assert j["status"] == "done" and time.time() - t0 < 30
    assert any(s["state"] == "error" for s in j["steps"]) and "still training" in j["result"]["notice"]
