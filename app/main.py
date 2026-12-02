"""Insight Engine — FastAPI backend.

Run:  uvicorn app.main:app --reload     then open http://localhost:8000
"""
from __future__ import annotations

import logging
import os
import time
import traceback

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .analytics.engine import run
from .catalog import catalog
from .connectors import load_file, load_sql, load_tableau, load_url
from .demo_data import build_demo_db
from .nlu.intent_model import DATA_DIR, INTENTS, model
from .nlu.parser import parse
from .suggest import suggestions_for

log = logging.getLogger("insight-engine")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "static")

app = FastAPI(title="Insight Engine", version="1.0")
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


@app.on_event("startup")
def startup():
    model.load_or_train()
    if os.environ.get("IE_LOAD_DEMO", "1") == "1":
        path = build_demo_db(os.path.join(DATA_DIR, "demo_retail.db"))
        frames, warns, details = load_sql(f"sqlite:///{path}")
        catalog.add_source("Demo Retail DB", "sql", frames, details, warns)


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


@app.get("/api/health")
def health():
    return {"ok": True, "tables": len(catalog.tables), "model": model.meta}


# ------------------------------------------------------------------ sources
@app.get("/api/sources")
def sources():
    return clean({"sources": catalog.to_json()})


def _add(name, type_, loader, *args, **kwargs):
    try:
        frames, warns, details = loader(*args, **kwargs)
    except Exception as e:  # noqa: BLE001
        log.warning("connect failed: %s", traceback.format_exc())
        raise HTTPException(400, f"Could not connect: {e}") from e
    if not frames:
        raise HTTPException(400, "Connected, but found no tables. " + " ".join(warns))
    src = catalog.add_source(name, type_, frames, details, warns)
    return clean({"source": next(s for s in catalog.to_json() if s["id"] == src.id)})


class SQLReq(BaseModel):
    url: str
    name: str | None = None
    db_schema: str | None = None
    tables: list[str] | None = None
    query: str | None = None
    row_limit: int = 200_000


@app.post("/api/connect/sql")
def connect_sql(r: SQLReq):
    name = r.name or r.url.split("@")[-1].split("?")[0].split("/")[-1] or "Database"
    return _add(name, "sql", load_sql, r.url, schema=r.db_schema, tables=r.tables, query=r.query,
                query_name=r.name or "custom_query", row_limit=r.row_limit)


@app.post("/api/connect/file")
async def connect_file(files: list[UploadFile] = File(...)):
    out = None
    for f in files:
        content = await f.read()
        out = _add(f.filename, "file", load_file, f.filename, content)
    return out


class URLReq(BaseModel):
    url: str
    name: str | None = None
    headers: dict | None = None


@app.post("/api/connect/url")
def connect_url(r: URLReq):
    return _add(r.name or r.url.split("/")[2], "url", load_url, r.url, name=r.name, headers=r.headers)


class TableauReq(BaseModel):
    server_url: str
    site: str = ""
    token_name: str
    token_secret: str
    project: str | None = None
    workbook: str | None = None
    max_views: int = 25
    include_datasources: bool = True


@app.post("/api/connect/tableau")
def connect_tableau(r: TableauReq):
    name = f"Tableau · {r.site or 'Default'}"
    return _add(name, "tableau", load_tableau, r.server_url, r.site, r.token_name, r.token_secret,
                project=r.project, workbook=r.workbook, max_views=r.max_views, include_datasources=r.include_datasources)


@app.delete("/api/sources/{source_id}")
def delete_source(source_id: str):
    if not catalog.remove_source(source_id):
        raise HTTPException(404, "Unknown source")
    for s in SESSIONS.values():
        lp = s.get("last_plan")
        if lp and lp.table not in catalog.tables:
            s.pop("last_plan", None)
    return {"ok": True}


@app.get("/api/suggestions")
def suggestions(table: str | None = None, session_id: str | None = None):
    t = catalog.get(table) if table else (max(catalog.tables.values(), key=lambda x: len(x.df)) if catalog.tables else None)
    if not t:
        return {"suggestions": ["what data do you have?"]}
    lp = SESSIONS.get(session_id or "", {}).get("last_plan")
    return {"table": t.name, "suggestions": suggestions_for(t, lp)}


@app.get("/api/preview/{table}")
def preview(table: str, n: int = 50):
    from .analytics.common import df_to_table
    t = catalog.get(table)
    if not t:
        raise HTTPException(404, "Unknown table")
    return clean({"table": df_to_table(t.df, n), "profile": t.profile})


# ------------------------------------------------------------------ ask
class AskReq(BaseModel):
    question: str
    session_id: str = "default"
    table: str | None = None
    force_intent: str | None = None


@app.post("/api/ask")
def ask(r: AskReq):
    q = r.question.strip()
    if not q:
        raise HTTPException(400, "Empty question")
    sess = SESSIONS.setdefault(r.session_id, {})
    ctx = {"last_plan": sess.get("last_plan"), "pinned_table": r.table}
    t0 = time.time()
    if not catalog.tables:
        return {"headline": "No data connected yet. Use **Connect data** to add a database, file, URL or Tableau Cloud.",
                "insights": [], "kpis": [], "charts": [], "table": None, "notes": [], "suggestions": []}
    plan = parse(q, catalog, ctx, force_intent=r.force_intent if r.force_intent in INTENTS else None)
    table = catalog.get(plan.table) if plan.table else None
    try:
        result = run(plan, table, catalog)
    except Exception as e:  # noqa: BLE001
        log.error("analysis failed: %s", traceback.format_exc())
        from .analytics.common import Result
        result = Result(headline=f"I understood the question but the analysis failed: {e}",
                        notes=["Try rephrasing, or pick a specific table in the sidebar."])
    if plan.intent not in ("help", "list_tables"):
        sess["last_plan"] = plan
    out = result.to_json()
    out["notes"] = plan.notes + out["notes"]
    interp = plan.to_json()
    interp["intent_label"] = INTENT_LABELS.get(plan.intent, plan.intent)
    interp["alternatives"] = [{"intent": i, "label": INTENT_LABELS.get(i, i), "p": p} for i, p in plan.alternatives]
    out["interpretation"] = interp
    out["suggestions"] = suggestions_for(table, plan) if table else []
    out["elapsed_ms"] = int((time.time() - t0) * 1000)
    return clean(out)


# ------------------------------------------------------------------ learning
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
    return {"model": model.meta, "intents": [{"id": i, "label": INTENT_LABELS[i]} for i in INTENTS]}
