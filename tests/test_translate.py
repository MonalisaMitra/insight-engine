"""Insight translation into Bengali and Hindi: figures and good/bad colours must survive, or the English is kept."""
import os
import tempfile
import time

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, llm  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_ai import _msg  # noqa: E402

SRC = ["Sales is **690.2K** for Nov 2025, {{good:up 40.7%}} ({{good:+199.7K}}) compared with Oct 2025.",
       "**West** contributes **37%** of Sales (about 1 in every 3)."]
BN = ["নভেম্বর 2025-এ বিক্রি **690.2K**, অক্টোবর 2025-এর তুলনায় {{good:40.7% বেড়েছে}} ({{good:+199.7K}})।",
      "বিক্রির **37%** আসে **West** থেকে (প্রতি 3 জনে প্রায় 1)।"]


@pytest.fixture
def claude(monkeypatch):
    """A scripted Claude for translation: returns the queued answers and records each request."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    llm._TCACHE.clear()
    auth._FAILS.clear()
    calls, queue = [], []

    def fake_chat(messages, **kw):
        calls.append(kw)
        if "submit_translation" not in str(kw.get("tool_choice")) or not queue:
            return _msg("ok", model="claude-test")           # other calls (the start-up check) get a plain reply
        return _msg(uses=[("submit_translation", {"translations": queue.pop(0)})], model="claude-test")
    monkeypatch.setattr(llm, "chat", fake_chat)
    return calls, queue


def test_translation_keeps_figures_and_colours(claude):
    calls, queue = claude
    queue.append(BN)
    r = llm.translate(SRC, "bn")
    assert r["texts"] == BN and r["kept_english"] == 0
    assert "Bengali" in calls[0]["system"] and calls[0]["tool_choice"]["name"] == "submit_translation"


def test_a_translation_that_changes_a_number_is_retried_then_kept_in_english(claude):
    calls, queue = claude
    wrong = [BN[0].replace("40.7%", "47%"), BN[1]]           # Claude changed a figure
    queue.extend([wrong, [wrong[0]]])                          # and does it again on the retry
    r = llm.translate(SRC, "hi")
    assert r["texts"] == [SRC[0], BN[1]] and r["kept_english"] == 1 and len(calls) == 2


def test_a_lost_colour_mark_is_not_accepted(claude):
    _, queue = claude
    no_mark = BN[0].replace("{{good:40.7% বেড়েছে}}", "40.7% বেড়েছে")
    queue.extend([[no_mark], [BN[0]]])                        # the retry gets it right
    assert llm.translate(SRC[:1], "bn")["texts"] == [BN[0]]


def test_translations_are_cached(claude):
    calls, queue = claude
    queue.append(BN)
    llm.translate(SRC, "bn")
    assert llm.translate(SRC, "bn")["texts"] == BN and len(calls) == 1


def test_only_bengali_and_hindi(claude):
    with pytest.raises(ValueError):
        llm.translate(SRC, "fr")


ENGINE = ["Leads is **1,581** for Nov 2025, {{bad:down 32.1%}} ({{bad:-746}}) compared with the previous month (Oct 2025), which was 2,327.",
          "**East** is highest at **293.4K** (43% of the 3 shown, about 2 in every 5); **South** is lowest at 155.1K."]


def test_endpoint_uses_claude_only_for_text_the_built_in_translator_cannot_cover(claude):
    calls, queue = claude
    free_text = "Online is where the growth is, at 61% of new orders."           # written freely, e.g. by Claude
    with TestClient(app) as c:
        queue.clear()
        calls.clear()
        queue.append(["অনলাইনেই বৃদ্ধি, নতুন অর্ডারের 61%।"])
        r = c.post("/api/translate", json={"texts": ENGINE + [free_text], "lang": "bn"}).json()
        assert r["built_in"] == 2 and r["kept_english"] == 0
        assert r["texts"][0].startswith("নভেম্বর 2025-এ Leads **1,581**") and "{{bad:32.1% কমেছে}}" in r["texts"][0]
        assert r["texts"][2] == "অনলাইনেই বৃদ্ধি, নতুন অর্ডারের 61%।"
        asked = [k for k in calls if "submit_translation" in str(k.get("tool_choice"))]
        assert len(asked) == 1                                                # one call, for the free text only
        assert c.post("/api/translate", json={"texts": SRC, "lang": "xx"}).status_code == 400


def test_endpoint_works_without_claude(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY") + tuple(llm.LEGACY_KEY_VARS):
        monkeypatch.delenv(k, raising=False)
    with TestClient(app) as c:
        r = c.post("/api/translate", json={"texts": ENGINE + ["Online is where the growth is."], "lang": "hi"}).json()
    assert r["ai_model"] is None and r["built_in"] == 2 and r["kept_english"] == 1
    assert r["texts"][0].startswith("नवंबर 2025 में Leads **1,581** रहा") and "{{bad:32.1% घटा}}" in r["texts"][0]
    assert "हर 5 में से लगभग 2" in r["texts"][1]
    assert r["texts"][2] == "Online is where the growth is."                  # no pattern and no Claude: stays English


def _demo_texts(c):
    """Every insight text the engine writes for a spread of questions and for the metrics pages."""
    qs = ["sales by month", "total sales by region", "discount trend", "compare sales online vs retail", "forecast sales",
          "overview", "top 5 products by sales", "average discount by category", "sales distribution",
          "correlation between sales and profit", "what drives profit", "anomalies in sales", "bottom 3 regions by profit",
          "sales this month vs last month", "quantity trend by category", "describe orders"]
    out = set()
    add = lambda s: s and isinstance(s, str) and s.strip() and out.add(s.strip())  # noqa: E731
    for q in qs:
        r = c.post("/api/ask", json={"question": q, "mode": "engine"}).json()
        add(r.get("headline"))
        for x in r.get("insights", []) + r.get("notes", []):
            add(x)
        for k in r.get("kpis", []):
            add(k.get("label")), add(k.get("sub"))
        for ch in r.get("charts", []):
            add(ch.get("title")), add(ch.get("caption"))
        p = r.get("pulse") or {}
        for x in p.get("summary", []):
            add(x)
        for cd in p.get("cards", []):
            add(cd.get("label")), add(cd.get("title")), add(cd.get("text"))
    for m in c.get("/api/metrics").json()["metrics"]:
        add(m.get("story")), add(m.get("compare_label"))
        if m.get("top_insight"):
            add(m["top_insight"]["title"]), add(m["top_insight"]["text"])
    return sorted(out)


@pytest.mark.parametrize("lang", ["bn", "hi"])
def test_every_engine_insight_has_an_exact_built_in_translation(lang):
    from app import i18n
    with TestClient(app) as c:
        for _ in range(120):
            cs = c.get("/api/connections").json()["connections"]
            if cs and all(x["status"].get("state") == "ready" for x in cs):
                break
            time.sleep(0.25)
        texts = _demo_texts(c)
    assert len(texts) > 150
    missing = [t for t in texts if i18n.translate_one(t, lang) is None]
    assert not missing, f"{len(missing)} texts have no {lang} translation, e.g. {missing[:3]}"
    changed = [t for t in texts if not llm._faithful(t, i18n.translate_one(t, lang))]
    assert not changed, f"figures or colours changed in {changed[:3]}"
