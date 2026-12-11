"""Optional AI layer. Works with any OpenAI-compatible chat API: Ollama Cloud (default when OLLAMA_API_KEY / AI_API_KEY
is set with AI_BASE_URL=https://ollama.com/v1), Qwen (Alibaba Model Studio / DashScope), and others.

Insight Engine still answers every question with its own models and calculations. When a Qwen API key is set,
three extras switch on:

  1. AI summaries  - rewrites an answer's computed facts as a short, natural paragraph (numbers are never invented:
                     the model only sees the figures the engine already calculated).
  2. Fallback      - when the built-in intent model isn't confident, Qwen rewrites the question into one the engine
                     understands, or decides it is an open-ended question for AI chat.
  3. AI chat       - open-ended questions about the data. Qwen can call the engine (`run_analysis`) to get real
                     numbers, so figures still come from your data, not from the model's memory.

Environment variables (the AI_* names win; QWEN_* / OLLAMA_* still work)
  AI_API_KEY      or OLLAMA_API_KEY / QWEN_API_KEY / DASHSCOPE_API_KEY   turns the AI layer on
  AI_BASE_URL     or QWEN_BASE_URL   e.g. https://ollama.com/v1 (Ollama Cloud)
                                     https://dashscope-intl.aliyuncs.com/compatible-mode/v1 (Qwen, international)
  AI_MODEL        or QWEN_MODEL      e.g. deepseek-v4.1-flash (Ollama Cloud), qwen-plus (Qwen)
  AI_ENABLED      set to 0 to switch the AI layer off without removing the key
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

import httpx

try:  # read the project's .env (the API key lives there locally; on a host, set real environment variables)
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
except ImportError:  # pragma: no cover
    pass

log = logging.getLogger("insight-engine.ai")

QWEN_BASE = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
OLLAMA_BASE = "https://ollama.com/v1"


def _env(*names: str) -> str:
    return next((os.environ[n].strip() for n in names if os.environ.get(n, "").strip()), "")


def _key() -> str:
    return _env("AI_API_KEY", "OLLAMA_API_KEY", "QWEN_API_KEY", "DASHSCOPE_API_KEY")


def enabled() -> bool:
    return bool(_key()) and os.environ.get("AI_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")


def base_url() -> str:
    url = _env("AI_BASE_URL", "QWEN_BASE_URL")
    if not url:
        url = OLLAMA_BASE if _env("OLLAMA_API_KEY") and not _env("AI_API_KEY") else QWEN_BASE
    return url.rstrip("/")


def model_name() -> str:
    return _env("AI_MODEL", "QWEN_MODEL") or ("deepseek-v4.1-flash" if "ollama.com" in base_url() else "qwen-plus")


def provider() -> str:
    u = base_url()
    return "Ollama Cloud" if "ollama" in u else "Qwen" if "dashscope" in u else "the AI provider"


STATUS: dict = {"checked": False, "ok": None, "error": None}


class AIError(RuntimeError):
    pass


def _explain(status: int, body: str) -> str:
    low, who = body.lower(), provider()
    if status == 401 or "invalid api" in low or "invalidapikey" in low or "incorrect api key" in low or "unauthorized" in low:
        return (f"{who} rejected the API key (401) at {base_url()}. Check AI_API_KEY, and that AI_BASE_URL matches "
                "the provider the key came from.")
    if status == 402 or "usage credits" in low or "subscribe" in low:
        return (f"{who} accepted the API key, but the account has no usage credits for '{model_name()}' (402). "
                "Add credits or a plan at https://ollama.com/plans, then try again." if "ollama" in base_url() else
                f"{who} accepted the API key, but the account has no credit for '{model_name()}' (402). Check billing.")
    if status == 404 or "model_not_found" in low or "model not exist" in low or "not found" in low:
        return f"{who} doesn't offer the model '{model_name()}' (404). Set AI_MODEL to a model your account can use."
    if status == 429:
        return f"{who} rate limit or usage quota reached (429). Try again shortly or check your plan's limits."
    if status == 403:
        return f"{who} refused the request (403): this model may need a paid plan or isn't enabled for the account."
    return f"{who} returned HTTP {status}: {body[:300]}"


def chat(messages: list[dict], *, tools: list | None = None, temperature: float = 0.2, max_tokens: int = 900,
         json_mode: bool = False, timeout: float = 60) -> dict:
    """One call to the chat-completions endpoint. Returns the assistant message dict."""
    if not enabled():
        raise AIError("AI is not configured. Set AI_API_KEY.")
    body: dict = {"model": model_name(), "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    if tools:
        body["tools"] = tools
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {_key()}", "Content-Type": "application/json"}
    last = None
    for attempt in range(3):
        try:
            r = httpx.post(f"{base_url()}/chat/completions", headers=headers, json=body, timeout=timeout)
        except httpx.HTTPError as e:
            last = AIError(f"Couldn't reach {provider()} at {base_url()}: {e}")
            time.sleep(1.5)
            continue
        if r.status_code == 200:
            data = r.json()
            STATUS.update(checked=True, ok=True, error=None)
            return data["choices"][0]["message"]
        last = AIError(_explain(r.status_code, r.text))
        if r.status_code in (400, 422) and ("response_format" in body or "tools" in body):
            # some models/providers don't support JSON mode or tool calling: retry without them
            body.pop("response_format", None) if "response_format" in body else body.pop("tools", None)
            continue
        if r.status_code not in (429, 500, 502, 503, 504):
            break
        time.sleep(2)
    STATUS.update(checked=True, ok=False, error=str(last))
    raise last


def ping() -> dict:
    """Checks the key/model with a tiny request. Used at start-up and by /api/ai/status."""
    if not enabled():
        STATUS.update(checked=True, ok=None, error=None)
        return status()
    try:
        chat([{"role": "user", "content": "Reply with the word OK."}], max_tokens=20, timeout=60)
        log.info("AI layer ready: %s via %s (%s)", model_name(), provider(), base_url())
    except AIError as e:
        log.warning("AI layer not working: %s", e)
    return status()


def status() -> dict:
    return {"enabled": enabled(), "model": model_name() if enabled() else None,
            "provider": provider() if enabled() else None, "ok": STATUS["ok"], "error": STATUS["error"]}


def parse_json(text: str) -> dict:
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(m.group(0) if m else text)
    except (json.JSONDecodeError, AttributeError):
        return {}


# ------------------------------------------------------------------ data context
def schema_context(catalog, max_tables: int = 12, max_values: int = 8) -> str:
    """A compact description of the tables in scope: columns, roles, ranges and common values (no raw rows)."""
    lines = []
    tables = sorted(catalog.tables.values(), key=lambda t: -len(t.df))[:max_tables]
    for t in tables:
        p, df = t.profile or {}, t.df
        lines.append(f"Table `{t.name}` ({len(df):,} rows{', from ' + t.group if t.group else ''})")
        for c in p.get("measures", [])[:15]:
            s = df[c].dropna()
            if len(s):
                lines.append(f"  - measure `{c}`: total {s.sum():,.2f}, avg {s.mean():,.2f}, min {s.min():,.2f}, max {s.max():,.2f}")
        for c in p.get("dimensions", [])[:15]:
            vc = df[c].astype(str).value_counts().head(max_values)
            vals = ", ".join(f"{v}" for v in vc.index)
            lines.append(f"  - category `{c}` ({df[c].nunique():,} distinct): {vals}")
        for c in p.get("dates", [])[:3]:
            s = df[c].dropna()
            if len(s):
                lines.append(f"  - date `{c}`: {s.min():%Y-%m-%d} to {s.max():%Y-%m-%d}")
        if t.synonyms:
            lines.append("  - business terms: " + ", ".join(f"{k} = {v}" for k, v in list(t.synonyms.items())[:10]))
    return "\n".join(lines) or "(no tables loaded)"


def answer_facts(res: dict, max_rows: int = 15) -> dict:
    """The parts of an engine answer worth showing to the model (already-computed numbers only)."""
    strip = lambda s: re.sub(r"[*▲▼■]", "", str(s or ""))  # noqa: E731
    facts = {"headline": strip(res.get("headline")), "kpis": [{k: v for k, v in kp.items() if k in ("label", "value", "delta", "sub")}
                                                               for kp in (res.get("kpis") or [])][:8],
             "insights": [strip(i) for i in (res.get("insights") or [])][:10]}
    p = res.get("pulse") or {}
    if p:
        facts["pulse"] = {"metric": (p.get("metric") or {}).get("name"), "value": p.get("value_fmt"),
                          "change": p.get("delta_fmt"), "change_pct": p.get("pct_fmt"), "period": p.get("period_label"),
                          "compared_with": p.get("compare_label"), "summary": [strip(s) for s in (p.get("summary") or [])][:6],
                          "cards": [strip(f"{c.get('title', '')}: {c.get('text', '')}") for c in (p.get("cards") or [])][:6]}
    t = res.get("table")
    if t and t.get("rows"):
        facts["table"] = {"columns": t["columns"], "rows": t["rows"][:max_rows], "total_rows": len(t["rows"])}
    return facts


# ------------------------------------------------------------------ 1. AI summaries + business insight
SUMMARY_SYSTEM = (
    "You are a senior business analyst. Explain an analysis result to a business user and say what it means for the "
    "business. Rules: use ONLY the numbers given in the facts, copied exactly as written; never invent, estimate or "
    "recompute figures; if the facts don't explain why something happened, don't guess. Plain English, no jargon, "
    "no headings. Name the segments, periods and values that matter.\n"
    "Reply with JSON only:\n"
    '{"summary": "2-4 sentence executive summary; lead with the most important finding; **bold** at most two key '
    'figures", "recommendations": ["2-4 concrete actions the business could take"], '
    '"risks": ["1-3 risks or watch-outs visible in the facts"], '
    '"next_questions": ["2-3 short follow-up questions to ask of the data"]}')


def _items(v, limit: int = 4) -> list[str]:
    v = v if isinstance(v, list) else [v] if v else []
    return [str(x).strip() for x in v if str(x).strip()][:limit]


def business_insight(question: str, res: dict) -> dict:
    """Executive summary plus recommended actions, risks and next questions, from the engine's computed facts."""
    facts = answer_facts(res)
    msg = chat([{"role": "system", "content": SUMMARY_SYSTEM},
                {"role": "user", "content": f"Question: {question}\n\nFacts (JSON):\n{json.dumps(facts, default=str)[:9000]}"}],
               temperature=0.3, max_tokens=700, json_mode=True)
    text = (msg.get("content") or "").strip()
    data = parse_json(text)
    if not data.get("summary"):  # the model ignored JSON mode: keep its text as the summary
        return {"summary": text, "recommendations": [], "risks": [], "next_questions": []}
    return {"summary": str(data["summary"]).strip(), "recommendations": _items(data.get("recommendations")),
            "risks": _items(data.get("risks"), 3), "next_questions": _items(data.get("next_questions"), 3)}


def summarize(question: str, res: dict) -> str:
    return business_insight(question, res)["summary"]


# ------------------------------------------------------------------ 2. fallback router
ROUTER_SYSTEM = (
    "You route questions for a data-analysis engine. The engine understands short, concrete questions such as: "
    "'total revenue', 'revenue by region', 'top 5 customers by profit in 2024', 'monthly sales trend', "
    "'compare revenue 2023 vs 2024', 'why did revenue drop last month', 'forecast sales for next 6 months', "
    "'any anomalies in orders', 'show orders where discount above 0.2', 'summarize sales'. "
    "Given the user's question and the available tables, reply with JSON only:\n"
    '{"action": "analysis", "question": "<one rewritten question using exact column/table names>"}  when one '
    "engine question answers it, or\n"
    '{"action": "chat"}  when it needs explanation, several analyses, advice or general discussion.')


def route(question: str, catalog, history: list | None = None) -> dict:
    ctx = schema_context(catalog, max_values=5)
    msgs = [{"role": "system", "content": ROUTER_SYSTEM},
            {"role": "user", "content": f"Tables:\n{ctx}\n\n"
                                        + (f"Previous question: {history[-1]}\n" if history else "")
                                        + f"Question: {question}"}]
    out = parse_json(chat(msgs, temperature=0, max_tokens=150, json_mode=True).get("content"))
    if out.get("action") == "analysis" and str(out.get("question") or "").strip():
        return {"action": "analysis", "question": str(out["question"]).strip()[:300]}
    return {"action": "chat"}


# ------------------------------------------------------------------ 3. AI chat with the engine as a tool
CHAT_SYSTEM = (
    "You are Insight Engine's AI analyst. You help business users understand their data.\n"
    "You have a tool, run_analysis, that runs a question on the user's real data with Insight Engine's own engine "
    "and returns exact results. Rules:\n"
    "- Any number you state must come from run_analysis results or the table description below. Never invent, "
    "estimate or round figures differently; if you can't get a number, say so.\n"
    "- Call run_analysis with short concrete questions (e.g. 'revenue by region', 'monthly profit trend in 2024', "
    "'top 5 products by quantity'). Use as few calls as needed (at most 4).\n"
    "- Answer in clear business language: a direct answer first, then 2-5 short bullet points with the evidence, "
    "then a suggested next question if useful. Use **bold** for key figures. Keep it under 220 words.\n"
    "- If the question is not about the data (e.g. how to use a feature, general advice), answer briefly and "
    "helpfully without calling the tool.\n\nAvailable data:\n{schema}")

TOOLS = [{"type": "function", "function": {
    "name": "run_analysis",
    "description": "Run one analysis question on the user's data with Insight Engine and get exact results "
                   "(headline, KPIs, insights, result table).",
    "parameters": {"type": "object", "properties": {
        "question": {"type": "string", "description": "A short, concrete analysis question using the table's column names."}},
        "required": ["question"]}}}]


def ai_chat(question: str, catalog, run_tool, history: list | None = None, max_calls: int = 4) -> dict:
    """Returns {"answer": markdown, "analyses": [(question, result_dict), ...]}."""
    msgs = [{"role": "system", "content": CHAT_SYSTEM.replace("{schema}", schema_context(catalog))}]
    for h in (history or [])[-4:]:
        msgs.append({"role": "user", "content": h})
    msgs.append({"role": "user", "content": question})
    analyses = []
    for _ in range(max_calls + 1):
        m = chat(msgs, tools=TOOLS if len(analyses) < max_calls else None, temperature=0.2, max_tokens=900)
        calls = m.get("tool_calls") or []
        if not calls:
            return {"answer": (m.get("content") or "").strip(), "analyses": analyses}
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
        for tc in calls:
            try:
                q = json.loads(tc["function"].get("arguments") or "{}").get("question", "")
            except json.JSONDecodeError:
                q = ""
            if q and len(analyses) < max_calls:
                res = run_tool(q)
                analyses.append((q, res))
                payload = answer_facts(res)
            else:
                payload = {"error": "No question given or call limit reached."}
            msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": json.dumps(payload, default=str)[:8000]})
    return {"answer": "I couldn't finish the analysis in time. Try a more specific question.", "analyses": analyses}
