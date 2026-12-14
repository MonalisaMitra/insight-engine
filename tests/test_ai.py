"""The optional Qwen layer, tested against a fake model (no network, no API key needed)."""
import json
import os
import tempfile
import time

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import llm  # noqa: E402
from app.main import app  # noqa: E402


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
def _fresh_ai_status():
    llm.STATUS.update(blocked_until=0.0, blocked_status=None, ok=None, error=None)
    yield
    llm.STATUS.update(blocked_until=0.0, blocked_status=None)


@pytest.fixture
def fake_qwen(monkeypatch):
    """Replaces the HTTP call with a scripted model and records what it was sent."""
    calls = []
    script = {}

    def fake_chat(messages, **kw):
        calls.append({"messages": messages, **kw})
        out = _fake_reply(messages, kw)
        out["_model"] = kw.get("model") or f"model-for-{kw.get('task', 'chat')}"
        return out

    def _fake_reply(messages, kw):
        sysmsg = messages[0]["content"]
        if sysmsg.startswith("You route"):
            return {"content": json.dumps(script.get("route", {"action": "chat"}))}
        if sysmsg.startswith("You are a senior business analyst"):
            if script.get("insight_text"):
                return {"content": script["insight_text"]}
            return {"content": json.dumps({"summary": "Revenue is **up**. Focus on the West.",
                                           "recommendations": ["Grow the West."], "risks": ["West concentration."],
                                           "next_questions": ["revenue by product in West"]})}
        if sysmsg.startswith("You are Insight Engine's AI analyst"):
            if kw.get("tools") and not any(m["role"] == "tool" for m in messages):
                return {"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "run_analysis", "arguments": json.dumps({"question": "revenue by region"})}}]}
            tool_out = next(m["content"] for m in messages if m["role"] == "tool")
            return {"content": "Here is what I found.\n- evidence: " + json.loads(tool_out)["headline"][:40]}
        return {"content": "OK"}

    monkeypatch.setenv("QWEN_API_KEY", "test-key")
    monkeypatch.setattr(llm, "chat", fake_chat)
    return calls, script


def test_ai_off_without_key(client, monkeypatch):
    for k in ("AI_API_KEY", "OLLAMA_API_KEY", "QWEN_API_KEY", "DASHSCOPE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert client.get("/api/ai/status").json()["enabled"] is False
    r = client.post("/api/ask", json={"question": "total revenue", "session_id": "ai0", "mode": "ai"}).json()
    assert "ai_answer" not in r and r["headline"]          # falls back to the engine
    assert client.post("/api/ai/summary", json={"question": "x", "result": {}}).status_code == 400


def test_summary_uses_only_engine_facts(client, fake_qwen):
    calls, _ = fake_qwen
    res = client.post("/api/ask", json={"question": "revenue by region", "session_id": "ai1"}).json()
    r = client.post("/api/ai/summary", json={"question": "revenue by region", "result": res}).json()
    assert "Focus on the West" in r["summary"]
    sent = calls[-1]["messages"][1]["content"]
    assert "Facts (JSON)" in sent and res["headline"].replace("**", "")[:20] in sent


def test_ai_chat_calls_engine_for_numbers(client, fake_qwen):
    calls, _ = fake_qwen
    r = client.post("/api/ask", json={"question": "what should I focus on?", "session_id": "ai2", "mode": "ai"}).json()
    assert r["ai_answer"].startswith("Here is what I found")
    assert r["ai_analyses"][0]["question"] == "revenue by region"
    assert r["charts"] or r["table"]                      # the engine's chart/table is shown with the answer
    assert "Table `" in calls[0]["messages"][0]["content"]  # schema context, not raw rows


def test_fallback_rewrites_unclear_question(client, fake_qwen):
    calls, script = fake_qwen
    script["route"] = {"action": "analysis", "question": "revenue by region"}
    r = client.post("/api/ask", json={"question": "zzqx blorp gizmo?", "session_id": "ai3"}).json()
    assert any("AI rephrased" in n for n in r["notes"])
    assert r["interpretation"]["intent"] == "breakdown"
    assert r["interpretation"]["question"] == "zzqx blorp gizmo?"


def test_engine_mode_never_calls_ai(client, fake_qwen):
    calls, _ = fake_qwen
    client.post("/api/ask", json={"question": "zzqx blorp gizmo?", "session_id": "ai4", "mode": "engine"})
    assert not calls


def test_ai_error_falls_back_to_engine(client, monkeypatch):
    monkeypatch.setenv("QWEN_API_KEY", "bad")

    def boom(*a, **k):
        raise llm.AIError("Qwen rejected the API key (401).")
    monkeypatch.setattr(llm, "chat", boom)
    r = client.post("/api/ask", json={"question": "total revenue", "session_id": "ai5", "mode": "ai"}).json()
    assert r["headline"] and "ai_answer" not in r


def test_provider_settings(monkeypatch):
    for k in ("AI_API_KEY", "OLLAMA_API_KEY", "QWEN_API_KEY", "DASHSCOPE_API_KEY", "AI_BASE_URL", "QWEN_BASE_URL", "AI_MODEL", "QWEN_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AI_API_KEY", "k")
    monkeypatch.setenv("AI_BASE_URL", "https://ollama.com/v1/")
    monkeypatch.setenv("AI_MODEL", "deepseek-v4.1-flash")
    assert (llm.base_url(), llm.model_name(), llm.provider()) == ("https://ollama.com/v1", "deepseek-v4.1-flash", "Ollama Cloud")


def test_business_insight_fields(client, fake_qwen):
    calls, script = fake_qwen
    res = client.post("/api/ask", json={"question": "revenue by region", "session_id": "bi", "mode": "engine"}).json()
    r = client.post("/api/ai/summary", json={"question": "revenue by region", "result": res}).json()
    assert r["summary"].startswith("Revenue is") and r["recommendations"] == ["Grow the West."]
    assert r["risks"] == ["West concentration."] and r["next_questions"] and r["model"]
    assert calls[-1]["json_mode"] is True
    script["insight_text"] = "Plain text, not JSON."
    r = client.post("/api/ai/summary", json={"question": "revenue by region", "result": res}).json()
    assert r["summary"] == "Plain text, not JSON." and r["recommendations"] == []


def test_ollama_cloud_defaults_and_no_credit_message(monkeypatch):
    for k in ("AI_API_KEY", "QWEN_API_KEY", "DASHSCOPE_API_KEY", "AI_BASE_URL", "QWEN_BASE_URL", "AI_MODEL", "QWEN_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OLLAMA_API_KEY", "k")
    assert llm.enabled() and llm.base_url() == "https://ollama.com/v1" and llm.model_name() == "deepseek-v4.1-flash"
    msg = llm._explain(402, '{"error":{"message":"Add usage credits or subscribe"}}')
    assert "no usage credits" in msg and "ollama.com/plans" in msg


# ---------------------------------------------------------------- several models
AI_VARS = ("AI_LOCAL", "AI_API_KEY", "OLLAMA_API_KEY", "GEMINI_API_KEY", "QWEN_API_KEY", "DASHSCOPE_API_KEY", "AI_BASE_URL", "QWEN_BASE_URL",
           "AI_MODEL", "QWEN_MODEL", "AI_MODEL_FAST", "AI_MODEL_INSIGHT", "AI_MODEL_DEEP", "AI_MODEL_FALLBACKS")


@pytest.fixture
def ollama_env(monkeypatch):
    for k in AI_VARS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AI_API_KEY", "k")
    monkeypatch.setenv("AI_BASE_URL", "https://ollama.com/v1")
    monkeypatch.setenv("AI_MODEL", "chat-model")
    return monkeypatch


def test_each_task_has_its_own_model(ollama_env):
    assert llm.task_model("chat") == "chat-model"
    assert llm.task_model("insight") == "chat-model"
    assert llm.task_model("fast") == "gpt-oss:20b" and llm.task_model("deep") == "kimi-k2.6"
    ollama_env.setenv("AI_MODEL_FAST", "tiny")
    ollama_env.setenv("AI_MODEL_DEEP", "big")
    ollama_env.setenv("AI_MODEL_FALLBACKS", "spare1, spare2")
    assert llm.candidates("fast") == ["tiny", "chat-model", "spare1", "spare2"]
    assert llm.candidates("deep", model="picked") == ["picked", "big", "chat-model", "spare1", "spare2"]
    assert llm.status()["models"] == {"fast": "tiny", "insight": "chat-model", "chat": "chat-model", "deep": "big"}


def test_falls_back_to_next_model_when_one_is_missing(ollama_env):
    ollama_env.setenv("AI_MODEL_FALLBACKS", "spare")
    tried = []

    def fake_call(model, *a):
        tried.append(model)
        if model != "spare":
            raise llm.AIError("not found", 404, model)
        return {"content": "hi", "_model": model}
    ollama_env.setattr(llm, "_call", fake_call)
    m = llm.chat([{"role": "user", "content": "x"}], task="fast")
    assert m["_model"] == "spare" and tried == ["gpt-oss:20b", "chat-model", "spare"]


def test_account_errors_stop_without_trying_other_models(ollama_env):
    tried = []

    def fake_call(model, *a):
        tried.append(model)
        raise llm.AIError("no credits", 402, model)
    ollama_env.setattr(llm, "_call", fake_call)
    with pytest.raises(llm.AIError):
        llm.chat([{"role": "user", "content": "x"}])
    assert tried == ["chat-model"]


def test_deep_analysis_and_model_pick(client, fake_qwen, monkeypatch):
    calls, _ = fake_qwen
    monkeypatch.setenv("AI_MODEL", "chat-model")
    r = client.post("/api/ask", json={"question": "how is the business doing?", "session_id": "deep", "mode": "deep"}).json()
    assert r["ai"]["mode"] == "deep" and r["ai_answer"]
    first = next(c for c in calls if "AI analyst" in c["messages"][0]["content"])
    assert first["task"] == "deep" and "DEEP ANALYSIS MODE" in first["messages"][0]["content"]
    calls.clear()
    client.post("/api/ask", json={"question": "what should I focus on?", "session_id": "pick", "mode": "ai",
                                  "ai_model": "chat-model"})
    assert calls[0]["model"] == "chat-model"
    calls.clear()
    client.post("/api/ask", json={"question": "what should I focus on?", "session_id": "pick2", "mode": "ai",
                                  "ai_model": "not-a-known-model"})
    assert calls[0]["model"] is None          # unknown names are ignored: Auto is used


def test_models_endpoint_falls_back_to_configured(client, ollama_env):
    def offline(*a, **k):
        raise llm.httpx.ConnectError("offline")
    ollama_env.setattr(llm.httpx, "get", offline)
    llm._CATALOG.update(at=0, models=[])
    r = client.get("/api/ai/models?refresh=true").json()
    ids = [m["id"] for m in r["models"]]
    assert r["enabled"] and "chat-model" in ids and "kimi-k2.6" in ids and r["tasks"]["deep"] == "kimi-k2.6"


def test_no_credits_pauses_ai_instead_of_retrying_every_answer(client, ollama_env):
    calls = []

    def no_credits(model, *a):
        calls.append(model)
        raise llm.AIError("no usage credits (402)", 402, model)
    ollama_env.setattr(llm, "_call", no_credits)
    res = client.post("/api/ask", json={"question": "revenue by region", "session_id": "nc", "mode": "engine"}).json()
    r1 = client.post("/api/ai/summary", json={"question": "q", "result": res})
    r2 = client.post("/api/ai/summary", json={"question": "q", "result": res})
    assert r1.status_code == 503 and r2.status_code == 503 and "402" in r2.json()["detail"]
    assert len(calls) == 1                                 # the second answer didn't call the provider again
    assert client.get("/api/ai/status").json()["blocked"] is True
    r = client.post("/api/ask", json={"question": "what should I focus on?", "session_id": "nc2", "mode": "ai"}).json()
    assert r["headline"] and "ai_answer" not in r          # chat still answers, from the engine
    ollama_env.setattr(llm, "_call", lambda model, *a: {"content": "OK", "_model": model})
    assert client.get("/api/ai/status?check=true").json()["ok"] is True   # Retry clears the pause
    assert client.get("/api/ai/status").json()["blocked"] is False


def test_gemini_free_tier_setup(monkeypatch):
    for k in AI_VARS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    assert llm.enabled() and llm.provider() == "Google Gemini"
    assert llm.base_url() == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert llm.model_name() == "gemini-3.8-flash" and llm.task_model("deep") == "gemini-3.8-flash"
    assert llm.fallbacks() == []


def test_free_local_ollama_needs_no_key(monkeypatch):
    for k in AI_VARS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AI_BASE_URL", "http://localhost:11434/v1")
    assert llm.enabled() and llm.is_local() and llm.provider() == "Ollama (local, free)"
    assert llm.model_name() == "qwen3:4b" and llm.task_model("deep") == "qwen3:4b" and llm.fallbacks() == []
    monkeypatch.setenv("AI_MODEL", "llama3.2:3b")
    assert all(llm.task_model(t) == "llama3.2:3b" for t in llm.TASKS)


def test_local_ollama_never_uses_cloud_models(client, monkeypatch):
    for k in AI_VARS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AI_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("AI_MODEL", "qwen3:4b")
    monkeypatch.setenv("AI_MODEL_FALLBACKS", "kimi-k2.6:cloud,gpt-oss:120b-cloud,llama3.2:3b")
    assert llm.candidates("chat", model="glm-5:cloud") == ["qwen3:4b", "llama3.2:3b"]

    class R:
        def raise_for_status(self): pass
        def json(self): return {"data": [{"id": "qwen3:4b"}, {"id": "kimi-k2.6:cloud"}, {"id": "llama3.2:3b"}]}
    monkeypatch.setattr(llm.httpx, "get", lambda *a, **k: R())
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: type("S", (), {"json": lambda self: {"capabilities": ["tools"]}})())
    llm._CATALOG.update(at=0, models=[])
    ids = [m["id"] for m in client.get("/api/ai/models?refresh=true").json()["models"]]
    assert ids == ["llama3.2:3b", "qwen3:4b"]


def test_ollama_on_your_mac_through_a_tunnel(monkeypatch):
    for k in AI_VARS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AI_BASE_URL", "https://monalisa-ai.ngrok-free.app/v1")
    assert llm.enabled() and llm.is_local() and llm.model_name() == "qwen3:4b"
    assert llm.provider() == "Ollama (local, free)" and llm.candidates("chat", "kimi-k2.6:cloud") == ["qwen3:4b"]
    monkeypatch.setenv("AI_BASE_URL", "https://ai.example.com/v1")
    monkeypatch.setenv("AI_LOCAL", "1")
    assert llm.enabled() and llm.is_local()
