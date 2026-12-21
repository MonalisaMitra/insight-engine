"""Data Insights powered by Halsa — FastAPI backend.

Run:  uvicorn app.main:app --reload     then open http://localhost:8000
"""
from __future__ import annotations

import io
import logging
import os
import re
import threading
import time
import traceback

import numpy as np
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agent, connmgr, llm, scheduler, sources, store
from .analytics import predict, pulse
from .analytics.common import Result, apply_filters, period_label
from .analytics.engine import run
from .catalog import catalog
from .nlu.intent_model import INTENTS, model
from .nlu.parser import parse
from .suggest import suggestions_for

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("insight-engine")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "static")

app = FastAPI(title="Data Insights powered by Halsa", version="4.0")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
SESSIONS: dict[str, dict] = {}

INTENT_LABELS = {
    "overview": "Summary & key insights", "aggregate": "Single number (KPI)", "breakdown": "Breakdown by category",
    "top_n": "Top / bottom ranking", "trend": "Trend over time", "compare": "Comparison",
    "distribution": "Distribution", "correlation": "Relationships & drivers", "anomaly": "Anomaly detection",
    "forecast": "Forecast", "show_rows": "Show records", "describe": "Describe table", "list_tables": "List data",
    "help": "Help",
}


def clean(o):
    """Make any nested structure JSON-safe (numpy types, NaN)."""
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if (np.isnan(f) or np.isinf(f)) else f
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def friendly(e: Exception) -> str:
    """Readable connection errors instead of raw driver dumps."""
    msg = str(getattr(e, "orig", None) or e)
    msg = re.sub(r"\(Background on this error at:.*?\)", "", msg)
    if re.match(r"^[\w ]+:\s*\n", msg):            # "Some Error: \n\n\t401001: summary\n\t\tdetail" — keep the detail
        msg = re.sub(r"\s+", " ", msg)
    msg = re.sub(r"^\([\w.]+\)\s*", "", msg).strip()
    low = msg.lower()
    hints = [("password authentication failed", "Wrong username or password."),
             ("access denied", "Wrong username or password, or this user has no access."),
             ("does not exist", None), ("could not translate host name", "Host not found — check the host name."),
             ("name or service not known", "Host not found — check the host name."),
             ("connection refused", "The server refused the connection — check host, port and firewall/allow-list."),
             ("timed out", "Connection timed out — the server may block outside IPs (add Render's outbound IPs to its allow-list)."),
             ("timeout", "Connection timed out — the server may block outside IPs (add Render's outbound IPs to its allow-list).")]
    for k, h in hints:
        if k in low:
            return (h + " " if h else "") + msg.split("\n")[0][:300]
    return msg.split("\n")[0][:400]


def user_of(x_user: str | None) -> str:
    return (x_user or "anonymous").strip()[:200] or "anonymous"


@app.on_event("startup")
def startup():
    threading.Thread(target=model.load_or_train, daemon=True).start()
    connmgr.seed_demo()
    connmgr.load_all_background()
    scheduler.start(run_question)
    if llm.enabled():
        threading.Thread(target=llm.ping, daemon=True).start()
    threading.Thread(target=warm_up, daemon=True).start()


def warm_up():
    """Pre-compute the heavy models once the data has loaded, so the agent and Predict page answer in seconds."""
    for _ in range(120):
        sc = connmgr.scoped()
        if sc.tables and not any(s.get("state") in ("loading", "queued") for s in connmgr.STATUS.values()):
            break
        time.sleep(5)
    else:
        return
    t0 = time.time()
    try:
        predict.cached(("fc", 3) + predict.catalog_key(sc), lambda: predict.metric_forecasts(sc, 3))
        t = predict.main_table(sc)
        if t is not None:
            agent.warm(sc, t)
        log.info("warm-up done in %.1fs", time.time() - t0)
    except Exception:  # noqa: BLE001
        log.warning("warm-up failed: %s", traceback.format_exc())


def _asset_version() -> str:
    import hashlib
    h = hashlib.md5()
    for root, _, files in os.walk(STATIC):
        for f in sorted(files):
            if f.endswith((".js", ".css")):
                h.update(open(os.path.join(root, f), "rb").read())
    return h.hexdigest()[:10]


ASSET_V = _asset_version()


def _versioned(name: str) -> HTMLResponse:
    html = open(os.path.join(STATIC, name), encoding="utf-8").read()
    for a in ("style.css", "render.js", "app.js", "agent.js", "predict.js", "motion.js"):
        html = html.replace(f"/static/{a}\"", f"/static/{a}?v={ASSET_V}\"")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.middleware("http")
async def revalidate_static(request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable" if request.url.query.startswith("v=") else "no-cache"
    return resp


@app.get("/")
def index():
    return _versioned("index.html")


@app.get("/s/{share_id}")
def share_page(share_id: str):
    return _versioned("share.html")


@app.get("/api/health")
def health():
    return {"ok": True, "tables": len(catalog.tables), "model_ready": model.pipe is not None,
            "store": store.engine.dialect.name, "smtp": scheduler.smtp_configured(), "ai": llm.status()}


# ================================================================== data connection wizard
@app.get("/api/source-types")
def source_types():
    return {"types": sources.public_types(include_hidden=True)}


@app.post("/api/wizard/upload")
async def wizard_upload(files: list[UploadFile] = File(...)):
    upload_id = store.new_id("tmp_")
    names = []
    for f in files:
        data = await f.read()
        if len(data) > 60 * 1024 * 1024:
            raise HTTPException(400, f"{f.filename} is larger than 60 MB.")
        store.save_blob(upload_id, f.filename, data)
        names.append(f.filename)
    return {"upload_id": upload_id, "files": names}


class WizardReq(BaseModel):
    type: str
    config: dict = {}
    upload_id: str | None = None
    copy_from: str | None = None        # "Copy from a saved connection"
    connection_id: str | None = None    # editing an existing connection
    objects: list | None = None


def _resolve(r: WizardReq) -> tuple[dict, list]:
    """Merge secrets from the saved connection being copied/edited; collect files."""
    cfg = {k: v for k, v in (r.config or {}).items() if v not in (None, "")}
    for ref in (r.copy_from, r.connection_id):
        if ref:
            saved = store.get_connection(ref, with_config=True)
            if saved:
                cfg = {**saved["config"], **cfg}
    files = store.get_blobs(r.upload_id) if r.upload_id else []
    if not files and r.connection_id:
        files = store.get_blobs(r.connection_id)
    if not files and r.copy_from:
        files = store.get_blobs(r.copy_from)
    return cfg, files


@app.post("/api/wizard/test")
def wizard_test(r: WizardReq):
    cfg, files = _resolve(r)
    t0 = time.time()
    try:
        objects, info = sources.list_objects(r.type, cfg, files)
    except Exception as e:  # noqa: BLE001
        log.info("test failed: %s", e)
        raise HTTPException(400, f"Connection failed: {friendly(e)}") from e
    return clean({"ok": True, "objects": objects, "info": info, "ms": int((time.time() - t0) * 1000)})


@app.post("/api/wizard/discover")
def wizard_discover(r: WizardReq):
    cfg, _ = _resolve(r)
    try:
        return {"databases": sources.discover_databases(r.type, cfg)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Could not list databases: {friendly(e)}") from e


@app.post("/api/wizard/columns")
def wizard_columns(r: WizardReq):
    """Columns of the selected objects, for the Rules step dropdowns."""
    cfg, files = _resolve(r)
    try:
        frames, _ = sources.load(r.type, cfg, r.objects or [], files, limit=500)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    from .analytics.profiler import clean_dataframe, profile_table
    out = {}
    for name, df, _, _ in frames:
        df = clean_dataframe(df)
        prof = profile_table(df)
        out[name] = [{"name": c, "role": i["role"]} for c, i in prof["columns"].items()]
    return {"columns": out}


class ConnectionReq(WizardReq):
    id: str | None = None
    name: str
    objects: list = []
    rules: dict = {}
    use_for_chat: bool = True


@app.post("/api/connections")
def save_connection(r: ConnectionReq, x_user: str | None = Header(default=None)):
    if r.type not in sources.SOURCE_TYPES:
        raise HTTPException(400, "Unknown source type")
    if not r.objects:
        raise HTTPException(400, "Select at least one object.")
    cfg, files = _resolve(WizardReq(type=r.type, config=r.config, upload_id=r.upload_id, copy_from=r.copy_from,
                                    connection_id=r.id or r.connection_id))
    conn = store.save_connection({"id": r.id, "name": r.name.strip() or sources.SOURCE_TYPES[r.type]["label"],
                                  "type": r.type, "config": cfg, "objects": r.objects, "rules": r.rules,
                                  "use_for_chat": r.use_for_chat, "created_by": user_of(x_user)})
    if r.upload_id:
        store.move_blobs(r.upload_id, conn["id"])
    elif r.copy_from and not store.get_blobs(conn["id"]):
        for fn, data in store.get_blobs(r.copy_from):
            store.save_blob(conn["id"], fn, data)
    st = connmgr.load_connection(store.get_connection(conn["id"], with_config=True))
    # rebuild multi connections that include this one
    for c in store.list_connections(with_config=True):
        if c["kind"] == "multi" and conn["id"] in c["members"]:
            connmgr.load_connection(c)
    return clean({"connection": _conn_json(store.get_connection(conn["id"])), "status": st})


def _conn_json(c: dict) -> dict:
    st = connmgr.STATUS.get(c["id"], {"state": "not loaded"})
    src = catalog.sources.get(c["id"])
    return {"id": c["id"], "name": c["name"], "type": c["type"], "kind": c["kind"],
            "type_label": "Multi DB" if c["kind"] == "multi" else sources.SOURCE_TYPES.get(c["type"], {}).get("label", c["type"]),
            "group": sources.SOURCE_TYPES.get(c["type"], {}).get("group", "databases"),
            "objects": c["objects"], "object_count": len(c["members"]) if c["kind"] == "multi" else len(c["objects"]),
            "members": c["members"], "rules": c["rules"], "config_public": c["config_public"],
            "use_for_chat": c["use_for_chat"], "created_by": c["created_by"], "created_at": c["created_at"],
            "updated_at": c["updated_at"], "status": st, "tables": list(src.tables) if src else [],
            "warnings": src.warnings if src else []}


@app.get("/api/connections")
def list_connections(search: str = "", type: str = "", date_from: float | None = None, date_to: float | None = None):
    out = []
    for c in store.list_connections():
        if search and search.lower() not in (c["name"] + " " + c["created_by"] + " " + c["type"]).lower():
            continue
        if type and (c["type"] != type and not (type == "multi" and c["kind"] == "multi")):
            continue
        if date_from and c["created_at"] < date_from:
            continue
        if date_to and c["created_at"] > date_to:
            continue
        out.append(_conn_json(c))
    return clean({"connections": out})


@app.get("/api/connections/{cid}")
def get_connection(cid: str):
    c = store.get_connection(cid)
    if not c:
        raise HTTPException(404, "Unknown connection")
    return clean(_conn_json(c))


class UseReq(BaseModel):
    use_for_chat: bool


@app.patch("/api/connections/{cid}/use")
def set_use(cid: str, r: UseReq):
    store.set_use_for_chat(cid, r.use_for_chat)
    c = store.get_connection(cid, with_config=True)
    if r.use_for_chat and cid not in catalog.sources:
        connmgr.load_connection(c)
    return {"ok": True}


@app.post("/api/connections/{cid}/reload")
def reload_connection(cid: str):
    c = store.get_connection(cid, with_config=True)
    if not c:
        raise HTTPException(404, "Unknown connection")
    return clean({"status": connmgr.load_connection(c)})


@app.delete("/api/connections/{cid}")
def delete_connection(cid: str):
    for c in store.list_connections():
        if c["kind"] == "multi" and cid in c["members"]:
            members = [m for m in c["members"] if m != cid]
            if len(members) < 2:
                store.delete_connection(c["id"])
                connmgr.unload(c["id"])
            else:
                store.save_connection({**store.get_connection(c["id"], with_config=True), "members": members})
                connmgr.load_connection(store.get_connection(c["id"], with_config=True))
    store.delete_connection(cid)
    connmgr.unload(cid)
    return {"ok": True}


class MultiReq(BaseModel):
    name: str
    members: list[str]
    combine: bool = True
    use_for_chat: bool = True


@app.post("/api/connections/multi")
def create_multi(r: MultiReq, x_user: str | None = Header(default=None)):
    members = [m for m in dict.fromkeys(r.members) if store.get_connection(m)]
    if len(members) < 2:
        raise HTTPException(400, "Select at least 2 connections to combine.")
    if any(store.get_connection(m)["kind"] == "multi" for m in members):
        raise HTTPException(400, "A Multi DB connection can't include another Multi DB connection.")
    c = store.save_connection({"name": r.name or "Multi DB connection", "type": "multi", "kind": "multi",
                               "members": members, "objects": [], "rules": {"combine": r.combine},
                               "use_for_chat": r.use_for_chat, "created_by": user_of(x_user)})
    st = connmgr.load_connection(store.get_connection(c["id"], with_config=True))
    return clean({"connection": _conn_json(store.get_connection(c["id"])), "status": st})


@app.get("/api/scope")
def scope():
    conns = [c for c in store.list_connections() if c["use_for_chat"]]
    sc = connmgr.scoped()
    return {"connections": [{"id": c["id"], "name": c["name"], "type": c["type"], "kind": c["kind"]} for c in conns],
            "tables": len(sc.tables), "all": len(store.list_connections())}


@app.get("/api/sources")
def sources_json():
    return clean({"sources": connmgr.scoped().to_json()})


@app.get("/api/suggestions")
def suggestions(table: str | None = None, session_id: str | None = None):
    sc = connmgr.scoped()
    t = sc.get(table) if table else (max(sc.tables.values(), key=lambda x: len(x.df)) if sc.tables else None)
    if not t:
        return {"suggestions": ["what data do you have?"]}
    lp = SESSIONS.get(session_id or "", {}).get("last_plan")
    return {"table": t.name, "suggestions": suggestions_for(t, lp)}


# ================================================================== ask
class AskReq(BaseModel):
    question: str
    session_id: str = "default"
    table: str | None = None
    force_intent: str | None = None
    scope: list[str] | None = None
    mode: str = "auto"          # auto: engine + AI fallback when unsure · ai: AI chat · deep: AI deep analysis · engine: no AI
    ai_model: str | None = None  # a model picked in the app; empty = the best model for each task


def _empty(msg: str, t0: float) -> dict:
    return {"headline": msg, "insights": [], "kpis": [], "charts": [], "table": None, "notes": [], "suggestions": [],
            "elapsed_ms": int((time.time() - t0) * 1000)}


def _needs_ai_fallback(plan, question: str) -> bool:
    return plan.confidence < 0.30 or (plan.intent == "help" and len(question.split()) > 4)


def run_question(question: str, table_hint: str | None = None, scope_sel: list | None = None,
                 session_id: str | None = None, force_intent: str | None = None, mode: str = "auto",
                 ai_model: str | None = None) -> dict:
    t0 = time.time()
    if model.pipe is None:
        model.load_or_train()
    sc = connmgr.scoped(scope_sel)
    if not sc.tables:
        loading = [s for s in connmgr.STATUS.values() if s.get("state") in ("loading", "queued")]
        return _empty("Your data is still loading — try again in a few seconds." if loading else
                      "No data is selected for chat. Open **Connections** and add a connection or switch on **Use for chat**.", t0)
    sess = SESSIONS.setdefault(session_id, {}) if session_id else {}
    history = list(sess.get("history", []))
    if session_id:
        sess["history"] = (history + [question])[-6:]
    use_ai = llm.enabled() and mode != "engine" and not force_intent

    if use_ai and mode in ("ai", "deep"):
        out = _ai_chat_answer(question, sc, table_hint, scope_sel, history, t0, ai_model, deep=mode == "deep")
        if out:
            return out

    ctx = {"last_plan": sess.get("last_plan"), "pinned_table": table_hint if table_hint in sc.tables else None}
    plan = parse(question, sc, ctx, force_intent=force_intent if force_intent in INTENTS else None)
    ai_note = None
    if use_ai and mode == "auto" and _needs_ai_fallback(plan, question):
        try:
            r = llm.route(question, sc, history)
        except llm.AIError as e:
            log.warning("AI fallback unavailable: %s", e)
            r = None
        if r and r["action"] == "chat":
            out = _ai_chat_answer(question, sc, table_hint, scope_sel, history, t0, ai_model)
            if out:
                return out
        elif r and r["question"].strip().lower() != question.strip().lower():
            plan2 = parse(r["question"], sc, ctx)
            if plan2.confidence >= plan.confidence:
                plan2.question = question
                plan = plan2
                ai_note = f"AI rephrased your question as “{r['question']}”."
    table = sc.get(plan.table) if plan.table else None
    try:
        result = run(plan, table, sc)
    except Exception as e:  # noqa: BLE001
        log.error("analysis failed: %s", traceback.format_exc())
        result = Result(headline=f"I understood the question but the analysis failed: {e}",
                        notes=["Try rephrasing, or pick a specific table in the sidebar."])
    if session_id is not None and plan.intent not in ("help", "list_tables"):
        sess["last_plan"] = plan
    out = result.to_json()
    out["notes"] = ([ai_note] if ai_note else []) + plan.notes + out["notes"]
    interp = plan.to_json()
    interp["intent_label"] = INTENT_LABELS.get(plan.intent, plan.intent)
    interp["alternatives"] = [{"intent": i, "label": INTENT_LABELS.get(i, i), "p": p} for i, p in plan.alternatives]
    if ai_note:
        interp["ai_rewrite"] = True
    if table is not None:
        interp["source"] = catalog.sources.get(table.source_id).name if table.source_id in catalog.sources else None
    out["interpretation"] = interp
    try:
        p = pulse_for_answer(plan, table, question)
        if p:
            out["pulse"] = {k: p[k] for k in ("metric", "value_fmt", "delta_fmt", "pct_fmt", "sentiment", "period_label",
                                              "compare_label", "spark", "summary", "cards", "grain_name")}
    except Exception:  # noqa: BLE001
        log.warning("pulse failed: %s", traceback.format_exc())
    out["suggestions"] = suggestions_for(table, plan) if table else []
    out["elapsed_ms"] = int((time.time() - t0) * 1000)
    return clean(out)


def _ai_chat_answer(question: str, sc, table_hint, scope_sel, history: list, t0: float,
                    ai_model: str | None = None, deep: bool = False) -> dict | None:
    """Open-ended answer from the AI model. Numbers come from the engine through the run_analysis tool."""
    def tool(q: str) -> dict:
        return run_question(q, table_hint, scope_sel, session_id=None, mode="engine")
    try:
        r = llm.ai_chat(question, sc, tool, history, model=llm.allowed_model(ai_model), deep=deep)
    except llm.AIError as e:
        log.warning("AI chat unavailable: %s", e)
        return None
    analyses = r["analyses"]
    out = _empty("", t0)
    out["ai_answer"] = r["answer"] or "I couldn't produce an answer. Try rephrasing the question."
    out["ai_analyses"] = [{"question": q, "headline": res.get("headline", "")} for q, res in analyses]
    visual = next((res for _, res in reversed(analyses) if res.get("charts") or res.get("table")), None)
    if visual:
        out["charts"] = (visual.get("charts") or [])[:2]
        out["table"] = visual.get("table")
        out["kpis"] = (visual.get("kpis") or [])[:4]
        out["interpretation"] = None
    out["suggestions"] = [q for q, _ in analyses][:3] or (visual or {}).get("suggestions", [])[:3]
    out["ai"] = {"model": r.get("model") or llm.model_name(), "mode": "deep" if deep else "chat"}
    out["elapsed_ms"] = int((time.time() - t0) * 1000)
    return clean(out)


@app.post("/api/ask")
def ask(r: AskReq):
    q = r.question.strip()
    if not q:
        raise HTTPException(400, "Empty question")
    mode = r.mode if r.mode in ("auto", "ai", "deep", "engine") else "auto"
    return run_question(q, r.table, r.scope, r.session_id, r.force_intent, mode, r.ai_model)


# ================================================================== AI layer (Claude)
@app.get("/api/ai/status")
def ai_status(check: bool = False):
    return llm.ping() if check else llm.status()


@app.get("/api/ai/models")
def ai_models(refresh: bool = False):
    """Models the AI provider offers (with tool-calling / reasoning / vision flags) and which one each task uses."""
    if not llm.enabled():
        return {"enabled": False, "models": [], "tasks": {}}
    return {"enabled": True, "provider": llm.provider(), "models": llm.list_models(refresh),
            "tasks": {t: llm.task_model(t) for t in llm.TASKS}, "fallbacks": llm.fallbacks()}


class SummaryReq(BaseModel):
    question: str
    result: dict
    ai_model: str | None = None


@app.post("/api/ai/summary")
def ai_summary(r: SummaryReq):
    if not llm.enabled():
        raise HTTPException(400, "AI is not configured. Set ANTHROPIC_API_KEY.")
    try:
        return llm.business_insight(r.question, r.result, model=llm.allowed_model(r.ai_model))
    except llm.AIError as e:
        # 503 = the AI account is unusable right now (bad key / no credits): the app stops asking until it's fixed
        raise HTTPException(503 if e.status in llm.ACCOUNT_ERRORS else 502, str(e)) from e


# ================================================================== Insights Agent
class AgentReq(BaseModel):
    question: str = ""
    scope: list[str] | None = None
    ai_model: str | None = None


@app.post("/api/agent/run")
def agent_run(r: AgentReq):
    sc = connmgr.scoped(r.scope)
    if not sc.tables:
        raise HTTPException(400, "No data is selected. Add a connection and switch on Use for chat.")

    def tool(q: str) -> dict:
        return run_question(q, None, r.scope, session_id=None, mode="engine")
    jid = agent.start(sc, tool, r.question.strip()[:500], llm.allowed_model(r.ai_model))
    return {"job_id": jid, "ai": agent.JOBS[jid]["ai"]}


@app.get("/api/agent/jobs/{jid}")
def agent_job(jid: str):
    j = agent.get(jid)
    if not j:
        raise HTTPException(404, "Unknown or expired agent run.")
    return clean({k: v for k, v in j.items() if k != "started"} | {"elapsed_s": round(time.time() - j["started"], 1)})


# ================================================================== predictions & business insights
def _ptable(table: str | None):
    sc = connmgr.scoped()
    t = sc.get(table) if table else predict.main_table(sc)
    if t is None:
        raise HTTPException(400, "No data is selected. Add a connection and switch on Use for chat.")
    return sc, t


PENDING_MSG = "Still computing on the server (it has a small CPU). This section refreshes itself in a few seconds."


def _safe(fn):
    try:
        return clean(fn())
    except predict.Pending:
        return {"error": PENDING_MSG, "pending": True}
    except Exception as e:  # noqa: BLE001
        log.warning("prediction failed: %s", traceback.format_exc())
        return {"error": f"Couldn't compute this: {e}"[:300]}


@app.get("/api/predict/tables")
def predict_tables():
    sc = connmgr.scoped()
    main = predict.main_table(sc)
    return {"main": main.name if main else None,
            "tables": [t.name for t in sc.tables.values() if t.profile.get("measures")]}


@app.get("/api/predict/forecasts")
def predict_forecasts(periods: int = 3):
    sc = connmgr.scoped()
    key = ("fc", periods) + predict.catalog_key(sc)
    return {"forecasts": _safe(lambda: predict.cached(key, lambda: predict.metric_forecasts(sc, max(1, min(periods, 12))), timeout=40))}


@app.get("/api/predict/customers")
def predict_customers(table: str | None = None):
    _, t = _ptable(table)
    return _safe(lambda: predict.cached_call("predict_customers", t, lambda: predict.customer_outlook(t), timeout=40))


@app.get("/api/predict/growth")
def predict_growth(table: str | None = None):
    _, t = _ptable(table)
    return _safe(lambda: predict.cached_call("growth_breakdown", t, lambda: predict.growth_breakdown(t), timeout=40))


@app.get("/api/predict/leaks")
def predict_leaks(table: str | None = None):
    _, t = _ptable(table)
    return _safe(lambda: predict.cached_call("profit_leaks", t, lambda: predict.profit_leaks(t), timeout=40))


@app.get("/api/predict/whatif")
def predict_whatif_options(table: str | None = None):
    _, t = _ptable(table)
    return clean(predict.whatif_options(t))


class WhatIfReq(BaseModel):
    table: str | None = None
    target: str | None = None
    lever: str
    change: float


@app.post("/api/predict/whatif")
def predict_whatif(r: WhatIfReq):
    _, t = _ptable(r.table)
    ch = max(-90.0, min(r.change, 200.0))
    return _safe(lambda: predict.cached_call("what_if", t, lambda: predict.what_if(t, r.target, r.lever, ch), timeout=40,
                                             target=r.target, lever=r.lever, change=ch))


# ================================================================== pulse-style metrics
PULSE_INTENTS = {"aggregate", "trend", "overview", "breakdown", "top_n"}


def _metric_followups(m: pulse.Metric) -> list[str]:
    meas = (m.measure or "records").replace("_", " ")
    out = [f"what drives {meas}?" if m.measure else f"number of records by {m.dims[0]}" if m.dims else "summarize"]
    if m.dims:
        out.append(f"{meas} by {m.dims[0].replace('_', ' ')}")
    out += [f"forecast {meas} for next 6 months", f"any anomalies in {meas}?"]
    if len(m.dims) > 1:
        out.append(f"top 5 {m.dims[1].replace('_', ' ')} by {meas}")
    return out


@app.get("/api/metrics")
def metrics(grain: str | None = None, compare: str = "prev"):
    sc = connmgr.scoped()
    out = []
    for m in pulse.define_metrics(sc):
        t = sc.get(m.table)
        try:
            a = pulse.analyze(t.df, m, grain, compare)
        except Exception:  # noqa: BLE001
            log.warning("metric %s failed: %s", m.id, traceback.format_exc())
            continue
        if not a:
            continue
        out.append({k: a[k] for k in ("metric", "value_fmt", "delta_fmt", "pct_fmt", "sentiment", "period_label",
                                      "compare_label", "spark", "headline", "grain", "allowed_grains", "complete", "pct")}
                   | {"top_insight": next((c for c in a["cards"] if c["type"] != "pop"), None)})
    return clean({"metrics": out})


@app.get("/api/metrics/{metric_id}")
def metric_detail(metric_id: str, grain: str | None = None, compare: str = "prev"):
    sc = connmgr.scoped()
    m = next((x for x in pulse.define_metrics(sc) if x.id == metric_id), None)
    if not m:
        raise HTTPException(404, "Unknown metric")
    t = sc.get(m.table)
    a = pulse.analyze(t.df, m, grain, compare)
    s = pulse._series(t.df.dropna(subset=[m.date_col]), m, a["grain"])
    a["history"] = {"type": "line", "title": f"{m.name} by {a['grain_name']}",
                    "labels": [period_label(i, a["grain"]) for i in s.index],
                    "series": [{"name": m.name, "data": [None if v != v else float(v) for v in s.values]}],
                    "format": "percent" if (m.measure and pulse.is_pct_col(m.measure, t.df[m.measure])) else "number"}
    a["followups"] = _metric_followups(m)
    return clean(a)


def pulse_for_answer(plan, table, question: str) -> dict | None:
    if plan.intent not in PULSE_INTENTS or plan.group or not table or not table.profile["dates"]:
        return None
    prof = table.profile
    measure = plan.measures[0] if plan.measures else (None if plan.agg == "count" else prof["primary_measure"])
    m = pulse.make_metric(table, measure, plan.agg if plan.measures else None, plan.date_col, plan.dimensions)
    if not m:
        return None
    df, _ = apply_filters(table.df, plan, prof)
    if df[m.date_col].notna().sum() < 3:
        return None
    compare = "yoy" if re.search(r"\b(yoy|year over year|same period|vs last year|than last year)\b", question, re.I) else "prev"
    a = pulse.analyze(df, m, plan.grain, compare, dims_priority=plan.dimensions)
    return a or None


# ================================================================== library
class LibraryReq(BaseModel):
    question: str
    title: str | None = None
    table: str | None = None
    result: dict


@app.post("/api/library")
def library_add(r: LibraryReq, x_user: str | None = Header(default=None)):
    rid = store.add_library(r.title or r.question, r.question, r.table, [], r.result, user_of(x_user))
    return {"id": rid}


@app.get("/api/library")
def library_list():
    return clean({"items": store.list_library()})


@app.get("/api/library/{rid}")
def library_get(rid: str):
    it = store.get_library(rid)
    if not it:
        raise HTTPException(404, "Not found")
    return clean(it)


@app.post("/api/library/{rid}/refresh")
def library_refresh(rid: str):
    it = store.get_library(rid)
    if not it:
        raise HTTPException(404, "Not found")
    res = run_question(it["question"], it["table_name"])
    store.update_library_result(rid, res)
    return clean({**it, "result": res})


@app.delete("/api/library/{rid}")
def library_delete(rid: str):
    store.delete_library(rid)
    return {"ok": True}


# ================================================================== schedules
class ScheduleReq(BaseModel):
    question: str
    title: str | None = None
    table: str | None = None
    freq: str = "daily"           # hourly | daily | weekly | monthly
    hour: int = 9
    minute: int = 0
    weekday: int = 0
    monthday: int = 1
    tz: str = "Asia/Kolkata"
    recipients: list[str] = []


@app.post("/api/schedules")
def schedule_add(r: ScheduleReq, x_user: str | None = Header(default=None)):
    if r.freq not in ("hourly", "daily", "weekly", "monthly"):
        raise HTTPException(400, "Frequency must be hourly, daily, weekly or monthly")
    s = r.model_dump()
    s["table_name"] = s.pop("table")
    s["title"] = r.title or r.question
    nxt = scheduler.next_run(s)
    rid = store.add_schedule(**s, active=True, created_by=user_of(x_user), next_run=nxt)
    return {"id": rid, "next_run": nxt, "email_enabled": scheduler.smtp_configured()}


@app.get("/api/schedules")
def schedule_list():
    return clean({"items": store.list_schedules(), "email_enabled": scheduler.smtp_configured()})


@app.get("/api/schedules/{rid}")
def schedule_get(rid: str):
    s = store.get_schedule(rid)
    if not s:
        raise HTTPException(404, "Not found")
    return clean(s)


class ActiveReq(BaseModel):
    active: bool


@app.patch("/api/schedules/{rid}")
def schedule_toggle(rid: str, r: ActiveReq):
    s = store.get_schedule(rid)
    store.update_schedule(rid, active=r.active, **({"next_run": scheduler.next_run(s)} if r.active else {}))
    return {"ok": True}


@app.post("/api/schedules/{rid}/run")
def schedule_run(rid: str):
    return scheduler.run_schedule(rid, run_question)


@app.delete("/api/schedules/{rid}")
def schedule_delete(rid: str):
    store.delete_schedule(rid)
    return {"ok": True}


# ================================================================== share, export, rating
class ShareReq(BaseModel):
    question: str
    title: str | None = None
    result: dict


@app.post("/api/share")
def share_add(r: ShareReq, x_user: str | None = Header(default=None)):
    sid = store.add_share(r.title or r.question, r.question, r.result, user_of(x_user))
    return {"id": sid, "path": f"/s/{sid}"}


@app.get("/api/share/{sid}")
def share_get(sid: str):
    s = store.get_share(sid)
    if not s:
        raise HTTPException(404, "This share link doesn't exist (it may have been created before a server reset).")
    return clean(s)


class ExportReq(BaseModel):
    title: str = "insight"
    columns: list[str]
    rows: list[list]


@app.post("/api/export/xlsx")
def export_xlsx(r: ExportReq):
    import pandas as pd
    buf = io.BytesIO()
    df = pd.DataFrame(r.rows, columns=r.columns)
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, index=False, sheet_name="Data")
        ws = xw.sheets["Data"]
        for i, c in enumerate(df.columns, start=1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = min(40, max(10, len(str(c)) + 4))
    buf.seek(0)
    fn = re.sub(r"[^\w\- ]+", "", r.title)[:60].strip() or "insight"
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{fn}.xlsx"'})


class RatingReq(BaseModel):
    question: str
    masked: str
    intent: str
    rating: int


@app.post("/api/rating")
def rating(r: RatingReq, x_user: str | None = Header(default=None)):
    store.add_rating(r.question, r.masked, r.intent, r.rating, user_of(x_user))
    if r.rating > 0 and r.intent in INTENTS:
        # a thumbs-up confirms the interpretation: learn it (in the background)
        threading.Thread(target=model.add_feedback, args=(r.question, r.masked, r.intent), daemon=True).start()
    return {"ok": True}


class FeedbackReq(BaseModel):
    question: str
    masked: str
    intent: str


@app.post("/api/feedback")
def feedback(r: FeedbackReq):
    try:
        meta = model.add_feedback(r.question, r.masked, r.intent)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "model": meta}


@app.get("/api/model")
def model_info():
    if model.pipe is None:
        model.load_or_train()
    return {"model": model.meta, "intents": [{"id": i, "label": INTENT_LABELS[i]} for i in INTENTS]}
