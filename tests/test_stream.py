"""Streaming endpoints: pieces arrive as SSE events and the final payload matches the plain endpoint."""
import json, os, tempfile
os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp())
from fastapi.testclient import TestClient
from app import llm, main


def _events(text):
    out = []
    for chunk in text.split("\n\n"):
        ev, data = None, ""
        for line in chunk.split("\n"):
            if line.startswith("event:"): ev = line[6:].strip()
            elif line.startswith("data:"): data += line[5:].strip()
        if ev and data: out.append((ev, json.loads(data)))
    return out


def test_partial_json_progressive():
    full = json.dumps({"headline": "Revenue up 12%", "insights": [{"type": "trend", "title": "Peak in May", "detail": "May was best", "sentiment": "good"}], "actions": ["Restock"]})
    seen = [llm.partial_json(full[:i]) for i in range(1, len(full) + 1)]
    assert all(s is None or isinstance(s, dict) for s in seen)
    assert seen[-1]["actions"] == ["Restock"]
    assert any(s and s.get("headline", "").startswith("Revenue") and "insights" not in s for s in seen)


def test_summary_stream_sends_headline_first(monkeypatch):
    monkeypatch.setattr(llm, "enabled", lambda: True)
    full = json.dumps({"headline": "Sales grew 18% on West region", "insights": [{"type": "driver", "title": "West", "detail": "Most growth", "sentiment": "good"}, {"type": "risk", "title": "Returns", "detail": "Rising", "sentiment": "bad"}], "actions": ["Focus West"], "watch": ["Returns"]})

    def fake(q, res, model=None):
        emit = llm.EMIT.get()
        import time
        for i in range(10, len(full) + 1, 12):
            emit({"type": "tool_json", "name": "submit_insight", "partial": full[:i]}); time.sleep(0.02)
        d = llm._normalise_insight(json.loads(full)); d["model"] = "test"; return d
    monkeypatch.setattr(llm, "business_insight", fake)
    r = TestClient(main.app).post("/api/ai/summary/stream", json={"question": "q", "result": {}})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ev = _events(r.text)
    parts = [d for e, d in ev if e == "partial"]
    assert parts and parts[0]["summary"] and len(parts[0]["insights"]) < 2
    assert ev[-1][0] == "done" and len(ev[-1][1]["insights"]) == 2


def test_ask_stream_tokens_and_done(monkeypatch):
    def fake_run(*a, **k):
        emit = llm.EMIT.get()
        emit({"type": "step", "question": "total sales by region"})
        emit({"type": "analysis", "question": "total sales by region", "result": {"headline": "West leads", "charts": [1, 2, 3]}})
        for w in ["West ", "is ", "ahead."]:
            emit({"type": "text", "text": w})
        return {"headline": "", "ai_answer": "West is ahead."}
    monkeypatch.setattr(main, "run_question", fake_run)
    r = TestClient(main.app).post("/api/ask/stream", json={"question": "who leads?"})
    ev = _events(r.text)
    kinds = [e for e, _ in ev]
    assert kinds[:2] == ["step", "analysis"] and kinds.count("token") == 3 and kinds[-1] == "done"
    assert "".join(d["text"] for e, d in ev if e == "token") == "West is ahead."
    assert len([d for e, d in ev if e == "analysis"][0]["result"]["charts"]) == 1


def test_stream_reports_errors(monkeypatch):
    def boom(*a, **k): raise main.HTTPException(400, "No data is selected.")
    monkeypatch.setattr(main, "run_question", boom)
    ev = _events(TestClient(main.app).post("/api/ask/stream", json={"question": "x"}).text)
    assert ev[-1] == ("error", {"detail": "No data is selected.", "status": 400})
