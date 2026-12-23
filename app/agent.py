"""Halsa Insights Agent: plans an investigation of the data, runs the ML toolkit and writes a decision brief.

With Claude (ANTHROPIC_API_KEY set): Claude decides which analyses to run (data health, forecasts, key drivers,
segmentation, anomaly detection, any engine question), reads the exact results and submits a structured brief:
executive summary, KPIs, findings ranked by business impact, recommended decisions with priority and expected impact,
risks and next questions. Every number comes from a tool result.

Without Claude: the same toolkit runs with sensible defaults and the brief is assembled from its findings, so the
agent still works (with less narrative).

Runs as a background job so the UI can show each step live: POST /api/agent/run, then GET /api/agent/jobs/{id}.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import traceback
import uuid

from . import llm
from .analytics import ml, predict
from .analytics.common import strip_marks

log = logging.getLogger("insight-engine.agent")
MAX_STEPS = 10
BUDGET = 55            # seconds for the whole investigation; the brief always arrives within a minute
JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


# ------------------------------------------------------------------ tools
def _table_arg(desc="Table name. Leave empty for the main table."):
    return {"type": "string", "description": desc}


TOOLS = [
    {"name": "list_data", "description": "List the tables in scope with their columns, roles (measure, category, date), "
                                         "ranges and common values. Call this first.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "data_health", "description": "Check a table's completeness, duplicates and date coverage before trusting it.",
     "input_schema": {"type": "object", "properties": {"table": _table_arg()}}},
    {"name": "forecast", "description": "Forecast a measure with a backtested model tournament (exponential smoothing, Theta, "
                                        "Holt-Winters, seasonal ridge, blends). Returns values, 80% ranges and accuracy.",
     "input_schema": {"type": "object", "properties": {
         "table": _table_arg(), "measure": {"type": "string", "description": "Measure to forecast (default: main measure)."},
         "periods": {"type": "integer", "description": "How many periods ahead (1-24, default 6)."},
         "grain": {"type": "string", "enum": ["D", "W", "M", "Q"], "description": "Time grain (default: automatic)."}}}},
    {"name": "key_drivers", "description": "Find what drives a measure (e.g. profit, revenue) or an outcome category "
                                           "(e.g. Won/Lost, churned). Trains ridge, random forest and gradient boosting, "
                                           "keeps the most accurate on held-out data and ranks drivers by permutation importance.",
     "input_schema": {"type": "object", "properties": {
         "table": _table_arg(), "target": {"type": "string", "description": "Measure or outcome column to explain."}},
         "required": ["target"]}},
    {"name": "segment", "description": "Cluster customers / accounts / products into behaviour segments (RFM when there is a "
                                       "date and amount; K-Means with the number of segments chosen by silhouette). "
                                       "Also returns how concentrated value is.",
     "input_schema": {"type": "object", "properties": {
         "table": _table_arg(), "entity": {"type": "string", "description": "Column identifying the entity (default: automatic)."},
         "measure": {"type": "string", "description": "Value measure (default: main measure)."}}}},
    {"name": "detect_anomalies", "description": "Find unusual periods (robust z-score against a rolling baseline) and "
                                                "unusual records (Isolation Forest).",
     "input_schema": {"type": "object", "properties": {
         "table": _table_arg(), "measure": {"type": "string", "description": "Measure to check (default: main measure)."}}}},
    {"name": "predict_customers", "description": "Predict, per customer/account, spend in the next 90 days and the chance "
                                                 "of going quiet (models learned from what happened after a past cut-off). "
                                                 "Returns expected revenue from existing customers, value at risk and who to contact first.",
     "input_schema": {"type": "object", "properties": {
         "table": _table_arg(), "entity": {"type": "string", "description": "Customer/account column (default: automatic)."},
         "measure": {"type": "string", "description": "Amount column (default: main measure)."}}}},
    {"name": "what_if", "description": "Simulate a scenario on a trained gradient-boosting model, e.g. lever 'discount' "
                                       "change -5 (percent-like columns move by points) and see the predicted effect on the target.",
     "input_schema": {"type": "object", "properties": {
         "table": _table_arg(), "target": {"type": "string", "description": "Outcome measure (default: profit)."},
         "lever": {"type": "string"}, "change": {"type": "number", "description": "Change in % (or points for rates)."}},
         "required": ["lever", "change"]}},
    {"name": "growth_breakdown", "description": "Explain the latest month's change of a measure vs the previous month and the "
                                                "same month last year: more/fewer orders vs bigger/smaller orders, and which "
                                                "category moved most.",
     "input_schema": {"type": "object", "properties": {"table": _table_arg(), "measure": {"type": "string"},
                                                       "dimension": {"type": "string"}}}},
    {"name": "profit_leaks", "description": "Find segments (1- and 2-way combinations of categories) that lose money, and "
                                            "profit by discount band.",
     "input_schema": {"type": "object", "properties": {"table": _table_arg()}}},
    {"name": "run_analysis", "description": "Ask the analytics engine one concrete question and get exact results, e.g. "
                                            "'profit by region', 'top 5 customers by sales in 2025', 'compare sales 2024 vs 2025', "
                                            "'why did sales drop last month'.",
     "input_schema": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}},
]

BRIEF_TOOL = {
    "name": "submit_brief",
    "description": "Submit the final decision brief. Call exactly once, when the investigation is done.",
    "input_schema": {"type": "object", "required": ["headline", "executive_summary", "findings", "decisions"], "properties": {
        "headline": {"type": "string", "description": "One sentence: the single most important takeaway."},
        "executive_summary": {"type": "string", "description": "3-5 sentences for a busy executive. **bold** at most 3 key figures."},
        "kpis": {"type": "array", "maxItems": 4, "items": {"type": "object", "required": ["label", "value"], "properties": {
            "label": {"type": "string"}, "value": {"type": "string"},
            "context": {"type": "string", "description": "e.g. '+12% vs previous 6 months'"},
            "tone": {"type": "string", "enum": ["good", "bad", "neutral"]}}}},
        "findings": {"type": "array", "minItems": 3, "maxItems": 7, "items": {"type": "object",
            "required": ["title", "detail", "impact", "category"], "properties": {
                "title": {"type": "string"}, "detail": {"type": "string", "description": "Evidence with exact figures."},
                "impact": {"type": "string", "enum": ["high", "medium", "low"]},
                "category": {"type": "string", "enum": ["growth", "profitability", "customers", "risk", "operations", "data quality"]}}}},
        "decisions": {"type": "array", "minItems": 2, "maxItems": 5, "items": {"type": "object",
            "required": ["action", "why", "priority"], "properties": {
                "action": {"type": "string", "description": "A concrete decision or action."},
                "why": {"type": "string", "description": "The evidence behind it."},
                "expected_impact": {"type": "string"},
                "priority": {"type": "string", "enum": ["now", "next", "later"]},
                "owner": {"type": "string", "description": "Team best placed to act, e.g. Sales, Finance, Marketing."}}}},
        "risks": {"type": "array", "maxItems": 4, "items": {"type": "string"}},
        "next_questions": {"type": "array", "maxItems": 4, "items": {"type": "string"}}}},
}

SYSTEM = """You are the Halsa Insights Agent, a senior data scientist and business strategist inside "Data Insights powered by Halsa".
Your job: investigate the user's data with the tools, then give leaders the insights they need to make important business decisions.

How to work
1. Call list_data first. Pick the table that matters most for the goal.
2. Check data_health on that table so you know whether to trust it.
3. Use the ML tools where they fit the data: forecast for any measure over time; key_drivers for profit, revenue, margin or
   an outcome category (won/lost, churned, converted); segment when there are customers, accounts or products;
   detect_anomalies for anything time-based; predict_customers when there are customers/accounts with dates and amounts;
   profit_leaks when there is a profit or margin column; growth_breakdown to explain the latest change; what_if to
   size the decision you recommend (e.g. the effect of cutting the biggest negative driver). Use run_analysis for concrete breakdowns that sharpen a finding
   (e.g. the region or product behind a driver). Stop when you have enough: at most {max_steps} tool calls.
4. Call submit_brief once with the brief.

Work fast — the whole investigation has under a minute. Request several tools in the SAME turn (they run in
parallel): turn 1 list_data + data_health + forecast + key_drivers + profit_leaks; turn 2 the predictions and
breakdowns you still need; turn 3 submit_brief. Never more than 4 turns.

Rules
- Every number in the brief must come from a tool result, copied exactly. Never invent, estimate or recompute figures.
- Prefer findings that change a decision: where money is made or lost, what is growing or shrinking, which customers matter, what is unusual, what the next periods look like.
- Mention model quality where it matters (e.g. "the driver model explains 77% of the variation"). If a model is weak, say the finding is directional.
- Decisions must be specific (who, what, which segment/region/product) and tied to evidence. No generic advice.
- Plain business English. No jargon like "permutation importance" in the brief; say "biggest driver".
"""


def _pick_table(catalog, name: str | None):
    if name:
        t = catalog.get(name)
        if t:
            return t
        key = re.sub(r"\W+", "", name.lower())
        for n, t in catalog.tables.items():
            if re.sub(r"\W+", "", n.lower()) == key or key in re.sub(r"\W+", "", n.lower()):
                return t
    return max(catalog.tables.values(), key=lambda t: (len(t.profile.get("measures", [])) > 0, len(t.df))) if catalog.tables else None


STEP_LABEL = {
    "list_data": "Reading the data model", "data_health": "Checking data quality",
    "forecast": "Forecasting with a backtested model tournament", "key_drivers": "Training driver models",
    "segment": "Segmenting with K-Means clustering", "detect_anomalies": "Scanning for anomalies",
    "run_analysis": "Running analysis", "submit_brief": "Writing the decision brief",
    "predict_customers": "Predicting customer spend and churn risk", "what_if": "Simulating a scenario",
    "growth_breakdown": "Breaking down growth", "profit_leaks": "Scanning for profit leaks",
}


def _label(name: str, args: dict) -> str:
    base = STEP_LABEL.get(name, name)
    if name == "run_analysis" and args.get("question"):
        return f"{base}: “{args['question']}”"
    if name == "key_drivers" and args.get("target"):
        return f"{base} for {args['target']}"
    if name in ("forecast", "detect_anomalies") and args.get("measure"):
        return f"{base} · {args['measure']}"
    if name == "what_if" and args.get("lever"):
        return f"{base}: {args['lever']} {float(args.get('change') or 0):+g}"
    if name == "segment" and args.get("entity"):
        return f"{base} · {args['entity']}"
    return base


def _strip_for_model(r: dict) -> dict:
    """Tool output for Claude: drop chart payloads (big, no new numbers)."""
    return {k: v for k, v in r.items() if k != "charts"}


class Toolbox:
    def __init__(self, catalog, run_question):
        self.catalog, self.run_question = catalog, run_question
        self.charts: list[dict] = []
        self.models: list[dict] = []
        self.analyses: list[dict] = []
        self.pending: list[str] = []

    def call(self, name: str, args: dict, timeout: float | None = None) -> dict:
        args = dict(args or {})
        if name not in ("list_data", "run_analysis"):
            t = _pick_table(self.catalog, args.get("table"))
            if t is not None:
                norm = _norm_args(name, t, args)
                try:
                    r = predict.cached_call(name, t, lambda: self._run(name, t, norm), timeout=timeout, **norm)
                except predict.Pending:
                    self.pending.append(name)
                    return {"error": "This model is still training on the server; it was skipped to keep the "
                                     "investigation under a minute and will be ready next time.", "pending": True}
                self._collect(name, t, r)
                return r
        return self._run_simple(name, args)

    def _run_simple(self, name: str, args: dict) -> dict:
        if name == "list_data":
            return {"tables": [t.summary() for t in self.catalog.tables.values()][:15],
                    "description": llm.schema_context(self.catalog)}
        if name == "run_analysis":
            q = str(args.get("question") or "").strip()
            if not q:
                return {"error": "question is required"}
            res = self.run_question(q)
            self.analyses.append({"question": q, "headline": res.get("headline", "")})
            if res.get("charts"):
                self.charts.append({**res["charts"][0], "source": q})
            return llm.answer_facts(res)
        return {"error": "No data in scope."}

    def _run(self, name: str, t, args: dict) -> dict:
        fn = {"data_health": lambda: ml.data_health(t),
              "forecast": lambda: ml.forecast_metric(t, args.get("measure"), periods=int(args.get("periods") or 6), grain=args.get("grain")),
              "key_drivers": lambda: ml.key_drivers(t, args.get("target")),
              "segment": lambda: ml.segments(t, args.get("entity"), args.get("measure")),
              "detect_anomalies": lambda: ml.anomalies(t, args.get("measure")),
              "predict_customers": lambda: predict.customer_outlook(t, args.get("entity"), args.get("measure")),
              "what_if": lambda: predict.what_if(t, args.get("target"), args.get("lever"), float(args.get("change") or 0)),
              "growth_breakdown": lambda: predict.growth_breakdown(t, args.get("measure"), dim=args.get("dimension")),
              "profit_leaks": lambda: predict.profit_leaks(t)}.get(name)
        if not fn:
            return {"error": f"Unknown tool {name}"}
        return fn()

    def _collect(self, name: str, t, r: dict):
        if r.get("charts"):
            self.charts.extend({**c, "source": name} for c in r["charts"][:1])
        m = r.get("model")
        if m and name not in ("data_health", "growth_breakdown", "profit_leaks"):
            self.models.append({"purpose": STEP_LABEL[name].split(" with ")[0].replace("Training ", "").capitalize(),
                                "target": r.get("target") or r.get("measure") or r.get("entity"), "table": t.name, **{
                                    k: m.get(k) for k in ("name", "metric", "score", "quality")}})


def _norm_args(name: str, t, args: dict) -> dict:
    """Same question, same cache entry: fill defaults and resolve column names."""
    prof = t.profile or {}
    a = {k: v for k, v in args.items() if k != "table" and v not in (None, "")}
    if name in ("forecast", "detect_anomalies"):
        a["measure"] = ml.resolve_column(t, a.get("measure"), ("measure",)) or prof.get("primary_measure")
    if name == "forecast":
        a["periods"] = int(a.get("periods") or 6)
    if name == "key_drivers":
        a["target"] = ml.resolve_column(t, a.get("target"), ("measure", "dimension")) or a.get("target")
    if name == "what_if":
        a["change"] = float(a.get("change") or 0)
    return a


def warm(catalog, t):
    """Run the default investigation once at start-up so later runs read from the cache."""
    prof = t.profile or {}
    box = Toolbox(catalog, lambda q: {})
    target = next((m for m in prof.get("measures", []) if re.search(r"profit|margin", m, re.I)), prof.get("primary_measure"))
    plan = [("data_health", {}), ("forecast", {}), ("profit_leaks", {}), ("growth_breakdown", {}),
            ("predict_customers", {}), ("segment", {}), ("detect_anomalies", {})]
    if target:
        plan.insert(2, ("key_drivers", {"target": target}))
    for name, args in plan:
        try:
            box.call(name, {"table": t.name, **args})
        except Exception:  # noqa: BLE001
            log.info("warm-up %s failed: %s", name, traceback.format_exc()[-300:])
    if target:
        try:
            predict._whatif_model(t, target)
        except Exception:  # noqa: BLE001
            pass


def _summary_of(result: dict) -> str:
    if result.get("error"):
        return result["error"]
    f = result.get("findings") or []
    if f:
        return f[0]
    if result.get("headline"):
        return strip_marks(result["headline"])
    if result.get("tables"):
        return f"{len(result['tables'])} table(s) in scope"
    return "done"


# ------------------------------------------------------------------ job runner
def start(catalog, run_question, question: str = "", model: str | None = None, owner: tuple | None = None) -> str:
    jid = uuid.uuid4().hex[:10]
    with _LOCK:
        for k in [k for k, j in JOBS.items() if time.time() - j["started"] > 3600]:
            JOBS.pop(k, None)
        JOBS[jid] = {"id": jid, "status": "running", "question": question, "steps": [], "result": None, "error": None,
                     "started": time.time(), "owner": owner, "ai": llm.enabled() and not llm.blocked()}
    threading.Thread(target=_run, args=(jid, catalog, run_question, question, model), daemon=True).start()
    return jid


def get(jid: str, owner: tuple | None = None) -> dict | None:
    """A run can only be read by the person who started it, in the space where they started it."""
    j = JOBS.get(jid)
    return j if j and j.get("owner") == owner else None


def _step(job: dict, name: str, args: dict, state: str = "running", summary: str = "") -> dict:
    s = {"tool": name, "label": _label(name, args), "state": state, "summary": summary, "t": round(time.time() - job["started"], 1)}
    job["steps"].append(s)
    return s


def _run(jid: str, catalog, run_question, question: str, model: str | None):
    job = JOBS[jid]
    box = Toolbox(catalog, run_question)
    try:
        if not catalog.tables:
            raise ValueError("No data is selected. Add a connection and switch on Use for chat.")
        brief = None
        if job["ai"]:
            try:
                brief = _claude_loop(job, box, question, model)
            except llm.AIError as e:
                log.warning("agent: Claude unavailable, using the built-in brief: %s", e)
                job["notice"] = ("Claude needed more than a minute, so this brief was assembled by the built-in models."
                                 if e.status == 408 else f"Claude was unavailable ({e}); this brief was assembled by the built-in models.")
        if brief is None:
            brief = _auto_brief(job, box, question)
        if box.pending and not brief.get("notice"):
            brief["notice"] = (f"{len(set(box.pending))} model(s) were still training on the server and were left out to keep "
                               "this under a minute; run it again shortly for the full brief.")
        brief["models"] = box.models
        brief["charts"] = _dedupe(box.charts)[:4]
        brief["steps"] = [{"label": s["label"], "summary": s["summary"]} for s in job["steps"] if s["state"] == "done"]
        brief["question"] = question
        brief["elapsed_s"] = round(time.time() - job["started"], 1)
        if job.get("notice"):
            brief["notice"] = job["notice"]
        job["result"] = brief
        job["status"] = "done"
    except Exception as e:  # noqa: BLE001
        log.error("agent failed: %s", traceback.format_exc())
        job["error"] = str(e)
        job["status"] = "error"


def _dedupe(charts):
    seen, out = set(), []
    for c in charts:
        k = c.get("title")
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out


def _claude_loop(job: dict, box: Toolbox, question: str, model: str | None) -> dict:
    goal = question.strip() or ("Give me the most important business insights in this data and the decisions we "
                                 "should take now.")
    msgs = [{"role": "user", "content": f"Goal: {goal}\n\nData in scope (summary):\n{llm.schema_context(box.catalog, max_values=5)}"}]
    used, calls = None, 0
    system = SYSTEM.replace("{max_steps}", str(MAX_STEPS))
    deadline = job["started"] + BUDGET
    for _ in range(MAX_STEPS + 3):
        finish = calls >= MAX_STEPS or deadline - time.time() < 22      # leave time to write the brief
        tools = [BRIEF_TOOL] if finish else TOOLS + [BRIEF_TOOL]
        m = llm.chat(msgs, system=system, task="agent", model=used or model, tools=tools, max_tokens=3000,
                     timeout=45, deadline=deadline,
                     tool_choice={"type": "tool", "name": "submit_brief"} if finish else None)
        used = m["_model"]
        job["model"] = used
        if not m["tool_uses"]:
            msgs += [{"role": "assistant", "content": m["content"] or [{"type": "text", "text": "…"}]},
                     {"role": "user", "content": "Please call submit_brief now with the brief."}]
            calls = MAX_STEPS
            continue
        msgs.append({"role": "assistant", "content": m["content"]})
        brief_use = next((tu for tu in m["tool_uses"] if tu["name"] == "submit_brief"), None)
        if brief_use:
            _step(job, "submit_brief", {}, "done", "Brief ready")
            brief = dict(brief_use["input"])
            brief["model"] = used
            brief["mode"] = "claude"
            return brief
        uses = m["tool_uses"]
        calls += len(uses)
        steps = [_step(job, tu["name"], tu["input"]) for tu in uses]

        tool_time = max(2.0, deadline - time.time() - 24)

        def run_one(tu):
            try:
                return box.call(tu["name"], tu["input"], timeout=tool_time)
            except Exception as e:  # noqa: BLE001
                log.warning("agent tool %s failed: %s", tu["name"], traceback.format_exc())
                return {"error": f"{type(e).__name__}: {e}"[:300]}
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, len(uses))) as ex:
            outs = list(ex.map(run_one, uses))
        results = []
        for tu, st, r in zip(uses, steps, outs):
            st.update(state="error" if r.get("error") else "done", summary=_summary_of(r))
            results.append({"type": "tool_result", "tool_use_id": tu["id"],
                            "content": strip_marks(json.dumps(ml_clean(_strip_for_model(r)), default=str))[:9000]})
        msgs.append({"role": "user", "content": results})
    raise llm.AIError("The agent did not finish its brief.")


def ml_clean(o):
    import numpy as np
    if isinstance(o, dict):
        return {str(k): ml_clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [ml_clean(v) for v in o]
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, float) and o != o:
        return None
    return o


# ------------------------------------------------------------------ built-in brief (no Claude)
def _auto_brief(job: dict, box: Toolbox, question: str) -> dict:
    t = _pick_table(box.catalog, None)
    prof = t.profile or {}
    res = {}
    plan = [("data_health", {"table": t.name}), ("forecast", {"table": t.name, "measure": prof.get("primary_measure")})]
    target = next((m for m in prof.get("measures", []) if re.search(r"profit|margin", m, re.I)), prof.get("primary_measure"))
    if target:
        plan.append(("key_drivers", {"table": t.name, "target": target}))
    plan += [("growth_breakdown", {"table": t.name}), ("profit_leaks", {"table": t.name}),
             ("predict_customers", {"table": t.name}), ("segment", {"table": t.name}),
             ("detect_anomalies", {"table": t.name, "measure": prof.get("primary_measure")})]
    end = job["started"] + BUDGET + 2
    for name, args in plan:
        st = _step(job, name, args)
        try:
            r = box.call(name, args, timeout=max(0.5, end - time.time()) if time.time() < end else 0.2)
        except Exception as e:  # noqa: BLE001
            r = {"error": str(e)[:200]}
        st.update(state="error" if r.get("error") else "done", summary=_summary_of(r))
        res[name] = r
    fc, dr, sg, an, hl = (res.get(k, {}) for k in ("forecast", "key_drivers", "segment", "detect_anomalies", "data_health"))
    gb, lk, cu = (res.get(k, {}) for k in ("growth_breakdown", "profit_leaks", "predict_customers"))
    findings, decisions, kpis, risks = [], [], [], []
    lead = None
    if not fc.get("error") and fc:
        chg = fc.get("change_vs_previous_pct")
        findings.append({"title": "Outlook for the next periods", "detail": " ".join(fc["findings"][:2]), "category": "growth",
                         "impact": "high" if chg is not None and abs(chg) > 10 else "medium"})
        kpis.append({"label": f"{fc['measure'].replace('_', ' ').title()} forecast · next {fc['periods']}",
                     "value": ml.fmt(fc["total"]), "context": f"{chg:+.1f}% vs previous" if chg is not None else "",
                     "tone": "good" if (chg or 0) > 0 else "bad" if (chg or 0) < 0 else "neutral"})
        if chg is not None and chg < -5:
            decisions.append({"action": f"Plan for a softer {fc['measure'].replace('_', ' ')} period: review pipeline and promotions now",
                              "why": fc["findings"][0], "priority": "now", "owner": "Sales & Finance"})
    if not dr.get("error") and dr.get("drivers"):
        tgt = dr["target"].replace("_", " ")
        findings.append({"title": f"What drives {tgt}", "detail": " ".join(dr["findings"][:3]),
                         "category": "profitability", "impact": "high" if dr["model"]["quality"] != "weak" else "medium"})
        # the lever to act on: a driver that pushes the target down (e.g. discount), else the best category to grow
        drag = next((d for d in dr["drivers"] if d.get("direction") == "down" and d.get("effect")), None)
        cat = next((d for d in dr["drivers"] if d.get("effect") and "highest for" in d["effect"]), None)
        if drag:
            impact = f"{drag['importance_pct']:.0f}% of what the model can explain about {tgt}"
            if drag["feature"] in prof.get("measures", []):
                args = {"table": t.name, "target": dr["target"], "lever": drag["feature"], "change": -5 if ml.is_pct_col(drag["feature"], t.df[drag["feature"]]) else -10}
                st = _step(job, "what_if", args)
                try:
                    wi = box.call("what_if", args, timeout=max(0.5, end - time.time()) if time.time() < end else 0.2)
                except Exception as e:  # noqa: BLE001
                    wi = {"error": str(e)[:200]}
                st.update(state="error" if wi.get("error") else "done", summary=_summary_of(wi))
                if not wi.get("error"):
                    lead = (f"{drag['feature'].replace('_', ' ').capitalize()} is the biggest drag on {tgt}: cutting it "
                            f"{wi['change_label'].lstrip('-')} is predicted to add {ml.fmt(wi['delta'])} ({wi['delta_pct']:+.1f}%)."
                            if wi["delta"] > 0 and wi.get("delta_pct") is not None else None)
                    impact = f"Simulated: {drag['feature'].replace('_', ' ')} {wi['change_label']} → {tgt} {'+' if wi['delta'] >= 0 else ''}{ml.fmt(wi['delta'])}" + (f" ({wi['delta_pct']:+.1f}%)" if wi.get("delta_pct") is not None else "")
            decisions.insert(0, {"action": f"Set guardrails on {drag['feature'].replace('_', ' ')}: it is the biggest drag on {tgt}",
                                 "why": drag["effect"][0].upper() + drag["effect"][1:] + ".", "priority": "now", "owner": "Commercial team",
                                 "expected_impact": impact})
        if cat:
            decisions.append({"action": f"Shift effort towards the strongest {cat['feature'].replace('_', ' ')}",
                              "why": cat["effect"][0].upper() + cat["effect"][1:] + ".", "priority": "next", "owner": "Sales & Marketing"})
    if gb.get("findings") and not gb.get("error"):
        findings.append({"title": f"Why {gb['measure'].replace('_', ' ')} changed in {gb['period']}", "detail": " ".join(gb["findings"]),
                         "category": "growth", "impact": "medium"})
    if lk.get("findings") and not lk.get("error"):
        findings.append({"title": "Where money is lost", "detail": " ".join(lk["findings"]), "category": "profitability", "impact": "high"})
        kpis.insert(0, {"label": "Lost on loss-making records", "value": ml.fmt(-lk["loss_from_losing_records"]),
                        "context": f"{lk['losing_share_pct']:.0f}% of records", "tone": "bad"})
        if lk.get("segments"):
            sgm = lk["segments"][0]
            decisions.append({"action": f"Fix or reprice the biggest loss-maker: {sgm['segment']}",
                              "why": f"It lost {ml.fmt(-sgm['loss'])} across {sgm['records']:,} records.", "priority": "now",
                              "owner": "Pricing & Finance"})
    if cu.get("findings") and not cu.get("error"):
        findings.append({"title": f"Prediction: {cu['entity_noun']} over the next {cu['horizon_days']} days",
                         "detail": " ".join(cu["findings"]), "category": "customers", "impact": "high"})
        kpis.append({"label": f"Expected from existing {cu['entity_noun']} · next {cu['horizon_days']}d",
                     "value": ml.fmt(cu["expected_value_next"]),
                     "context": f"{cu['expected_change_pct']:+.1f}% vs last {cu['horizon_days']}d" if cu.get("expected_change_pct") is not None else "",
                     "tone": "bad" if (cu.get("expected_change_pct") or 0) < 0 else "good"})
        if cu.get("top_at_risk"):
            decisions.append({"action": f"Account managers to contact the {min(10, cu['at_risk_count'] or 10)} highest-value at-risk {cu['entity_noun']} this week",
                              "why": cu["findings"][1], "priority": "now", "owner": "Account management",
                              "expected_impact": f"Protects up to {ml.fmt(cu['value_at_risk'])}"})
    if not sg.get("error") and sg.get("segments"):
        findings.append({"title": f"{sg.get('entity_label', sg['entity']).capitalize()} segments", "detail": " ".join(sg["findings"][1:4]),
                         "category": "customers", "impact": "medium"})
        if sg.get("top20_share") is not None:
            kpis.append({"label": f"Value from top 20% of {sg.get('entity_noun', 'entities')}", "value": f"{sg['top20_share']:.0f}%", "context": "concentration",
                         "tone": "bad" if sg["top20_share"] > 60 else "neutral"})
        risky = next((s for s in sg["segments"] if s["segment"] in ("At risk", "Hibernating", "Needs attention")), None)
        if risky:
            decisions.append({"action": f"Run a win-back plan for the {risky['segment']} segment ({risky['entities']} "
                                        f"{sg.get('entity_noun', sg['entity'])})", "why": f"They hold {risky['share_of_value']}% of value.",
                              "priority": "next", "owner": "Marketing / Account management"})
    if an.get("findings") and not an.get("error"):
        findings.append({"title": "Unusual periods and records", "detail": " ".join(an["findings"][:3]), "category": "risk",
                         "impact": "medium" if an.get("time_anomalies") else "low"})
        if an.get("time_anomalies"):
            risks.append(an["findings"][0])
    if hl.get("findings"):
        findings.append({"title": "Data quality", "detail": " ".join(hl["findings"]), "category": "data quality", "impact": "low"})
    if len(decisions) < 2:
        decisions.append({"action": "Review these findings with the business owners and set targets for the top metric",
                          "why": "Turns the analysis into accountable actions.", "priority": "next", "owner": "Leadership"})
    _step(job, "submit_brief", {}, "done", "Brief ready")
    headline = lead or (fc.get("findings") or dr.get("findings") or ["Here is what your data says."])[0]
    firsts = [f["detail"].split(". ")[0].rstrip(".") + "." for f in findings[:4]]
    summary = " ".join(x for x in firsts if x.rstrip(".") not in headline)
    return {"headline": headline, "executive_summary": summary, "kpis": kpis[:4], "findings": findings[:8],
            "decisions": decisions[:4], "risks": risks, "mode": "built-in", "model": None,
            "next_questions": [f"what drives {target}?" if target else "summarize", "top 10 customers by sales",
                               "forecast sales for next 12 months"][:3]}
