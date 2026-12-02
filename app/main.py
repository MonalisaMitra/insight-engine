"""Insight Engine — FastAPI backend.

Run:  uvicorn app.main:app --reload     then open http://localhost:8000
"""
from __future__ import annotations

import logging
import os
import re
import time
import traceback

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .analytics.engine import run
from .catalog import catalog
from .analytics import pulse
from .analytics.common import apply_filters
from .connectors import discover_databases, load_file, load_sql, load_sql_multi, load_tableau, load_url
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


class MultiSQLReq(BaseModel):
    urls: list[str] | None = None
    server_url: str | None = None
    databases: list[str] | None = None
    name: str | None = None
    combine: bool = True
    row_limit: int = 200_000


@app.post("/api/connect/sql-multi")
def connect_sql_multi(r: MultiSQLReq):
    urls = [u.strip() for u in (r.urls or []) if u.strip()]
    name = r.name or (f"{len(urls)} databases" if urls else (r.server_url or "Server").split("@")[-1].split("/")[0])
    return _add(name, "multi-db", load_sql_multi, urls=urls, server_url=r.server_url or None,
                databases=r.databases or None, combine=r.combine, row_limit=r.row_limit)


class DiscoverReq(BaseModel):
    server_url: str


@app.post("/api/discover-databases")
def discover(r: DiscoverReq):
    try:
        return {"databases": discover_databases(r.server_url)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Could not list databases: {e}") from e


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
    try:
        p = pulse_for_answer(plan, table, q)
        if p:
            out["pulse"] = {k: p[k] for k in ("metric", "value_fmt", "delta_fmt", "pct_fmt", "sentiment", "period_label",
                                              "compare_label", "spark", "summary", "cards", "grain_name")}
    except Exception:  # noqa: BLE001
        log.warning("pulse failed: %s", traceback.format_exc())
    out["suggestions"] = suggestions_for(table, plan) if table else []
    out["elapsed_ms"] = int((time.time() - t0) * 1000)
    return clean(out)


# ------------------------------------------------------------------ pulse-style metrics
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
    out = []
    for m in pulse.define_metrics(catalog):
        t = catalog.get(m.table)
        try:
            a = pulse.analyze(t.df, m, grain, compare)
        except Exception:  # noqa: BLE001
            log.warning("metric %s failed: %s", m.id, traceback.format_exc())
            continue
        if not a:
            continue
        out.append({k: a[k] for k in ("metric", "value_fmt", "delta_fmt", "pct_fmt", "sentiment", "period_label",
                                      "compare_label", "spark", "headline", "grain", "allowed_grains", "complete")}
                   | {"top_insight": next((c for c in a["cards"] if c["type"] != "pop"), None)})
    return clean({"metrics": out})


@app.get("/api/metrics/{metric_id}")
def metric_detail(metric_id: str, grain: str | None = None, compare: str = "prev"):
    m = next((x for x in pulse.define_metrics(catalog) if x.id == metric_id), None)
    if not m:
        raise HTTPException(404, "Unknown metric")
    t = catalog.get(m.table)
    a = pulse.analyze(t.df, m, grain, compare)
    s = pulse._series(t.df.dropna(subset=[m.date_col]), m, a["grain"])
    from .analytics.common import period_label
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
