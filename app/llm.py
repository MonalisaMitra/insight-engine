"""AI layer powered by Claude (Anthropic Messages API).

Data Insights still answers every question with its own models and calculations. With a Claude API key, these extras
switch on:

  1. AI business insight - turns an answer's computed facts into an executive summary, actions, risks and next
                           questions (Claude only sees figures the engine already calculated, never raw tables).
  2. Fallback            - when the built-in intent model isn't confident, Claude rewrites the question into one the
                           engine understands, or hands it to AI chat.
  3. AI chat             - open-ended questions. Claude calls the engine (`run_analysis`) to get real numbers.
  4. Insights Agent      - see app/agent.py: Claude plans an investigation and runs the ML toolkit
                           (drivers, segments, anomalies, forecasts) to produce a decision brief.

Environment variables
  ANTHROPIC_API_KEY        turns the AI layer on (CLAUDE_API_KEY, or a sk-ant- key in AI_API_KEY, also works).
                           Never commit it: set it in Render.
  CLAUDE_MODEL             chat model                        default claude-sonnet-5-5
  CLAUDE_MODEL_FAST        routing unclear questions          default claude-haiku-5-5
  CLAUDE_MODEL_INSIGHT     business-insight panel             default claude-sonnet-5-5
  CLAUDE_MODEL_DEEP        deep analysis                      default claude-sonnet-5-5
  CLAUDE_MODEL_AGENT       Insights Agent                     default claude-sonnet-5-5
  CLAUDE_MODEL_FALLBACKS   tried in order if a model is unavailable   default claude-sonnet-5-5,claude-haiku-5-5
  AI_ENABLED               set to 0 to switch AI off without removing the key
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import os
import re
import time

import httpx
import numpy as np

from .analytics.common import strip_marks

try:  # local development: read .env (on a host, set real environment variables)
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
except ImportError:  # pragma: no cover
    pass

log = logging.getLogger("insight-engine.ai")

API_URL = "https://api.anthropic.com"
API_VERSION = "2023-06-01"
DEFAULTS = {"chat": "claude-sonnet-5-5", "fast": "claude-haiku-5-5", "insight": "claude-sonnet-5-5",
            "deep": "claude-sonnet-5-5", "agent": "claude-sonnet-5-5"}   # Sonnet: strong and fast enough for a 1-minute budget
DEFAULT_FALLBACKS = "claude-sonnet-5-5,claude-haiku-5-5"
TASKS = ("fast", "insight", "chat", "deep", "agent")
ENV_FOR = {"chat": "CLAUDE_MODEL", "fast": "CLAUDE_MODEL_FAST", "insight": "CLAUDE_MODEL_INSIGHT",
           "deep": "CLAUDE_MODEL_DEEP", "agent": "CLAUDE_MODEL_AGENT"}


def _env(*names: str) -> str:
    return next((os.environ[n].strip() for n in names if os.environ.get(n, "").strip()), "")


LEGACY_KEY_VARS = ("AI_API_KEY", "QWEN_API_KEY", "OLLAMA_API_KEY")


def _key() -> str:
    """ANTHROPIC_API_KEY (or CLAUDE_API_KEY). A Claude key (sk-ant-...) left in an older variable name such as
    AI_API_KEY also works, so an existing deployment can keep its settings."""
    k = _env("ANTHROPIC_API_KEY", "CLAUDE_API_KEY")
    if k:
        return k
    return next((v for v in (_env(n) for n in LEGACY_KEY_VARS) if v.startswith("sk-ant-")), "")


def enabled() -> bool:
    return bool(_key()) and os.environ.get("AI_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")


def base_url() -> str:
    """API root including /v1. ANTHROPIC_BASE_URL (optional, e.g. a proxy) follows the SDK convention: no /v1."""
    root = (_env("ANTHROPIC_BASE_URL") or API_URL).rstrip("/")
    return root if root.endswith("/v1") else root + "/v1"


def provider() -> str:
    return "Claude (Anthropic)"


def model_name() -> str:
    return task_model("chat")


def task_model(task: str) -> str:
    return _env(ENV_FOR.get(task, "CLAUDE_MODEL")) or DEFAULTS.get(task, DEFAULTS["chat"])


def _split(v: str) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def fallbacks() -> list[str]:
    return _split(_env("CLAUDE_MODEL_FALLBACKS") or DEFAULT_FALLBACKS)


def candidates(task: str = "chat", model: str | None = None) -> list[str]:
    """Models to try, in order: the user's pick, the task's model, the chat model, then the fallbacks."""
    out = []
    for m in [model, task_model(task), model_name(), *fallbacks()]:
        if m and m not in out:
            out.append(m)
    return out


def configured_models() -> list[str]:
    out = candidates("chat")
    for t in TASKS:
        if task_model(t) not in out:
            out.append(task_model(t))
    return out


STATUS: dict = {"checked": False, "ok": None, "error": None, "blocked_until": 0.0, "blocked_status": None}
BLOCK_SECONDS = {401: 600, 402: 600, 403: 600, 429: 60}


def blocked() -> bool:
    """True while the account is known to be unusable (bad key, no credit, rate limit)."""
    return time.time() < STATUS["blocked_until"]


class AIError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, model: str | None = None):
        super().__init__(message)
        self.status, self.model = status, model


# About the account, not one model: trying another model won't help.
ACCOUNT_ERRORS = (401, 402, 403, 429)


def _explain(status: int, body: str, model: str) -> tuple[str, int]:
    """Readable message and a normalised status (low credit -> 402)."""
    try:
        err = json.loads(body).get("error", {})
        msg, etype = err.get("message", body), err.get("type", "")
    except (ValueError, AttributeError):
        msg, etype = body, ""
    low = (msg or "").lower()
    if status == 401 or etype == "authentication_error":
        return ("Claude rejected the API key (401). Check ANTHROPIC_API_KEY in your Render environment; create a key "
                "at console.anthropic.com → API keys.", 401)
    if "credit balance" in low or "billing" in low:
        return ("Your Anthropic account has no credit left. Add credit under Plans & Billing at console.anthropic.com.", 402)
    if status == 403 or etype == "permission_error":
        return f"This API key can't use '{model}' (403).", 403
    if status == 404 or etype == "not_found_error":
        return f"Claude model '{model}' wasn't found (404). Check the CLAUDE_MODEL settings.", 404
    if status == 429 or etype == "rate_limit_error":
        return "Claude rate limit reached (429). Try again shortly.", 429
    if status == 529 or etype == "overloaded_error":
        return "Claude is temporarily overloaded (529).", 529
    return f"Claude returned HTTP {status}: {str(msg)[:300]}", status


# A callback that receives live events while Claude is writing ({"type": "text", "text": ...} or
# {"type": "tool_json", "name": ..., "partial": ...}). Set per request by the streaming endpoints.
EMIT: contextvars.ContextVar = contextvars.ContextVar("ie_emit", default=None)


def partial_json(s: str):
    """Best-effort parse of an unfinished JSON object (streamed tool input). Returns a dict or None."""
    s = (s or "").strip()
    if not s:
        return None
    for _ in range(40):
        stack, in_str, esc = [], False, False
        for ch in s:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch in "{[":
                stack.append(ch)
            elif ch in "}]" and stack:
                stack.pop()
        cand = s + ('"' if in_str else "")
        cand = re.sub(r"[,:]\s*$", "", cand.rstrip())
        cand = re.sub(r'(?:,|\{)\s*"[^"]*"\s*$', lambda m: m.group(0)[0] if m.group(0)[0] == "{" else "", cand)
        cand += "".join("}" if c == "{" else "]" for c in reversed(stack))
        try:
            v = json.loads(cand)
            return v if isinstance(v, dict) else None
        except json.JSONDecodeError:
            cut = max(s.rfind(","), s.rfind("{", 0, len(s) - 1), s.rfind("[", 0, len(s) - 1))
            if cut <= 0:
                return None
            s = s[:cut]
    return None


def _stream_call(body: dict, model: str, timeout: float, emit) -> dict:
    """Messages API with stream=true: forwards text and tool-input deltas to `emit`, returns the full message."""
    blocks, tool_json, stop, used = {}, {}, None, model
    with httpx.stream("POST", f"{base_url()}/messages", headers=_headers(), json={**body, "stream": True}, timeout=timeout) as r:
        if r.status_code != 200:
            r.read()
            msg, status = _explain(r.status_code, r.text, model)
            if r.status_code == 400:
                log.warning("Claude %s rejected the request (400): %s", model, r.text[:400])
            raise AIError(msg, status, model)
        event = None
        for line in r.iter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            try:
                d = json.loads(line[5:])
            except ValueError:
                continue
            kind = d.get("type") or event
            if kind == "message_start":
                used = (d.get("message") or {}).get("model") or model
            elif kind == "content_block_start":
                b = dict(d.get("content_block") or {})
                if b.get("type") == "text":
                    b["text"] = b.get("text") or ""
                blocks[d["index"]] = b
                if b.get("type") == "tool_use":
                    tool_json[d["index"]] = ""
            elif kind == "content_block_delta":
                delta, i = d.get("delta") or {}, d["index"]
                if delta.get("type") == "text_delta":
                    blocks[i]["text"] += delta.get("text", "")
                    emit({"type": "text", "text": delta.get("text", "")})
                elif delta.get("type") == "input_json_delta":
                    tool_json[i] += delta.get("partial_json", "")
                    emit({"type": "tool_json", "name": blocks[i].get("name"), "partial": tool_json[i]})
            elif kind == "message_delta":
                stop = (d.get("delta") or {}).get("stop_reason") or stop
            elif kind == "error":
                err = d.get("error") or {}
                raise AIError(f"Claude stream error: {err.get('message', 'unknown')}", 529 if err.get("type") == "overloaded_error" else 500, model)
    content = []
    for i in sorted(blocks):
        b = blocks[i]
        if b.get("type") == "tool_use":
            try:
                b["input"] = json.loads(tool_json.get(i) or "{}")
            except ValueError:
                b["input"] = partial_json(tool_json.get(i) or "") or {}
        content.append(b)
    return _parse({"content": content, "stop_reason": stop, "model": used}, model)


def _headers() -> dict:
    return {"x-api-key": _key(), "anthropic-version": API_VERSION, "content-type": "application/json"}


def _call(model: str, system: str, messages: list[dict], tools, max_tokens: int, temperature: float | None,
          timeout: float, tool_choice: dict | None = None, deadline: float | None = None) -> dict:
    """One model, with retries for transient errors."""
    body: dict = {"model": model, "max_tokens": max_tokens, "messages": messages}
    if system:
        body["system"] = system
    if tools:
        body["tools"] = tools
        if tool_choice:
            body["tool_choice"] = tool_choice
    if temperature is not None:
        body["temperature"] = temperature
    last = None
    for attempt in range(3):
        if deadline is not None:
            left = deadline - time.time()
            if left < 3:
                break
            timeout = min(timeout, left)
        emit = EMIT.get()
        if emit is not None:
            try:
                return _stream_call(body, model, timeout, emit)
            except httpx.TimeoutException:
                last = AIError(f"Claude ('{model}') didn't answer within {int(timeout)}s.", 408, model)
                break
            except httpx.HTTPError as e:
                last = AIError(f"Couldn't reach Claude with '{model}': {e}", None, model)
                continue
            except AIError as e:
                last = e
                if e.status not in (500, 502, 503, 504, 529):
                    break
                time.sleep(1.5)
                continue
        try:
            r = httpx.post(f"{base_url()}/messages", headers=_headers(), json=body, timeout=timeout)
        except httpx.TimeoutException:
            last = AIError(f"Claude ('{model}') didn't answer within {int(timeout)}s.", 408, model)
            if deadline is not None:
                break
            continue
        except httpx.HTTPError as e:
            last = AIError(f"Couldn't reach Claude with '{model}': {e}", None, model)
            time.sleep(1.0)
            continue
        if r.status_code == 200:
            return _parse(r.json(), model)
        msg, status = _explain(r.status_code, r.text, model)
        last = AIError(msg, status, model)
        if r.status_code == 400:
            log.warning("Claude %s rejected the request (400): %s", model, r.text[:400])
        if status == 400 and temperature is not None and "temperature" in r.text.lower():
            body.pop("temperature", None)   # some models fix the sampling settings
            temperature = None
            continue
        if status not in (500, 502, 503, 504, 529):
            break
        time.sleep(1.5)
    raise last or AIError("Claude didn't answer in time.", 408, model)


def _parse(data: dict, model: str) -> dict:
    blocks = data.get("content") or []
    text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
    uses = [{"id": b["id"], "name": b["name"], "input": b.get("input") or {}} for b in blocks if b.get("type") == "tool_use"]
    return {"text": text, "tool_uses": uses, "content": blocks, "stop_reason": data.get("stop_reason"),
            "usage": data.get("usage") or {}, "_model": data.get("model") or model}


def chat(messages: list[dict], *, system: str = "", task: str = "chat", model: str | None = None,
         tools: list | None = None, temperature: float | None = None, max_tokens: int = 1200,
         timeout: float = 90, tool_choice: dict | None = None, deadline: float | None = None) -> dict:
    """Ask the best model for `task`; if it is missing or failing, try the next one.
    Returns {"text", "tool_uses", "content", "stop_reason", "_model"}."""
    if not enabled():
        raise AIError("AI is not configured. Set ANTHROPIC_API_KEY.")
    if blocked():
        raise AIError(STATUS["error"] or "The Claude account is unavailable.", STATUS["blocked_status"])
    tried, last = [], None
    for m in candidates(task, model):
        if deadline is not None:
            left = deadline - time.time()
            if left < 4:
                last = last or AIError("Claude took too long; showing the built-in result instead.", 408, m)
                break
            timeout = min(timeout, left)
        try:
            msg = _call(m, system, messages, tools, max_tokens, temperature, timeout, tool_choice, deadline) \
                if (tool_choice or deadline) else _call(m, system, messages, tools, max_tokens, temperature, timeout)
        except AIError as e:
            tried.append(m)
            last = e
            if e.status in ACCOUNT_ERRORS:
                STATUS.update(blocked_until=time.time() + BLOCK_SECONDS[e.status], blocked_status=e.status)
                break
            log.info("Claude model %s unavailable for %s (%s); trying the next one", m, task, e.status or "network")
            continue
        STATUS.update(checked=True, ok=True, error=None, blocked_until=0.0, blocked_status=None)
        if tried:
            log.info("Claude %s answered by %s after %s failed", task, m, ", ".join(tried))
        return msg
    STATUS.update(checked=True, ok=False, error=str(last))
    raise last


def ping() -> dict:
    """Checks the key with a tiny request. Used at start-up and by /api/ai/status?check=true."""
    STATUS.update(blocked_until=0.0)
    if not enabled():
        STATUS.update(checked=True, ok=None, error=None)
        return status()
    try:
        m = chat([{"role": "user", "content": "Reply with the word OK."}], task="fast", max_tokens=10, timeout=30)
        log.info("Claude ready (%s). Models: %s", m["_model"], ", ".join(f"{t}={task_model(t)}" for t in TASKS))
    except AIError as e:
        log.warning("Claude not working: %s", e)
    return status()


def status() -> dict:
    on = enabled()
    return {"enabled": on, "model": model_name() if on else None, "provider": provider() if on else None,
            "models": {t: task_model(t) for t in TASKS} if on else {}, "fallbacks": fallbacks() if on else [],
            "ok": STATUS["ok"], "error": STATUS["error"], "blocked": blocked(), "blocked_status": STATUS["blocked_status"]}


# ---------------------------------------------------------------- live model catalog
_CATALOG: dict = {"at": 0.0, "models": []}


def list_models(refresh: bool = False) -> list[dict]:
    """Claude models the key can use (every Claude model supports tool use). Cached for 6 hours."""
    if not enabled():
        return []
    if not refresh and _CATALOG["models"] and time.time() - _CATALOG["at"] < 6 * 3600:
        return _CATALOG["models"]
    models = []
    try:
        r = httpx.get(f"{base_url()}/models", headers=_headers(), params={"limit": 100}, timeout=20)
        r.raise_for_status()
        models = [{"id": m["id"], "name": m.get("display_name") or m["id"], "tools": True, "thinking": None, "vision": True}
                  for m in r.json().get("data", []) if str(m.get("id", "")).startswith("claude")]
    except (httpx.HTTPError, ValueError, KeyError) as e:
        log.info("Couldn't read Claude's model list (%s); using the configured models", e)
    if not models:
        models = [{"id": m, "name": m, "tools": True, "thinking": None, "vision": True} for m in configured_models()]
    _CATALOG.update(at=time.time(), models=models)
    return models


def allowed_model(name: str | None) -> str | None:
    """A model the user picked in the app, if it is one we know about."""
    if not name:
        return None
    known = set(configured_models()) | {m["id"] for m in (_CATALOG["models"] or [])}
    return name if name in known else None


def parse_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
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
            lines.append(f"  - category `{c}` ({df[c].nunique():,} distinct): " + ", ".join(map(str, vc.index)))
        for c in p.get("dates", [])[:3]:
            s = df[c].dropna()
            if len(s):
                lines.append(f"  - date `{c}`: {s.min():%Y-%m-%d} to {s.max():%Y-%m-%d}")
        if t.synonyms:
            lines.append("  - business terms: " + ", ".join(f"{k} = {v}" for k, v in list(t.synonyms.items())[:10]))
    return "\n".join(lines) or "(no tables loaded)"


def answer_facts(res: dict, max_rows: int = 15) -> dict:
    """The parts of an engine answer worth showing to the model (already-computed numbers only)."""
    strip = lambda s: re.sub(r"[*▲▼■]", "", strip_marks(s))  # noqa: E731
    facts = {"headline": strip(res.get("headline")),
             "kpis": [{k: v for k, v in kp.items() if k in ("label", "value", "delta", "sub")} for kp in (res.get("kpis") or [])][:8],
             "insights": [strip(i) for i in (res.get("insights") or [])][:10]}
    p = res.get("pulse") or {}
    hib = res.get("higher_is_better")
    if hib is None and (p.get("metric") or {}).get("polarity") is not None:
        hib = p["metric"]["polarity"] > 0
    if hib is not None:
        facts["higher_is_better"] = bool(hib)
    caps = [strip(c.get("caption")) for c in (res.get("charts") or []) if c.get("caption")]
    if caps:
        facts["chart_readings"] = caps[:4]
    if p:
        facts["pulse"] = {"metric": (p.get("metric") or {}).get("name"), "value": p.get("value_fmt"),
                          "change": p.get("delta_fmt"), "change_pct": p.get("pct_fmt"), "period": p.get("period_label"),
                          "compared_with": p.get("compare_label"), "summary": [strip(s) for s in (p.get("summary") or [])][:6],
                          "cards": [strip(f"{c.get('title', '')}: {c.get('text', '')}") for c in (p.get("cards") or [])][:6]}
    t = res.get("table")
    if t and t.get("rows"):
        facts["table"] = {"columns": t["columns"], "rows": t["rows"][:max_rows], "total_rows": len(t["rows"])}
    return facts


# ------------------------------------------------------------------ 1. business insight (Tableau Pulse style)
SUMMARY_SYSTEM = (
    "You write business insights in the style of Tableau Pulse for a business head who has 20 seconds. "
    "Use ONLY numbers that appear in the facts, copied exactly; never invent, estimate or recompute. "
    "No filler, no hedging, no adjectives like 'impressive' or 'robust', no restating the question. "
    "Lead with the metric, the direction and the size of the change. Name the segment, period and value. "
    "Each insight is one finding, not a paragraph. "
    "Write changes in plain words a non-analyst understands: 'up 12.3%', 'down 4.0%', 'about 2 in every 5', never '+12.3%' or 'Δ'. "
    "Mark every change or comparison figure by what it means for the business: {{good:up 12.3%}} for good news, "
    "{{bad:down 4.0%}} for bad news (when higher_is_better is false, a rise is bad: {{bad:up 8.1%}}). "
    "Put other key figures in **bold**. Use each mark only around the figure, never around a whole sentence. "
    "Call submit_insight once.")

INSIGHT_TOOL = {
    "name": "submit_insight",
    "description": "Submit the insight for this result.",
    "input_schema": {"type": "object", "required": ["headline", "insights", "actions"], "properties": {
        "headline": {"type": "string", "description": "One sentence, at most 22 words: metric, direction, size, period. "
                                                      "e.g. 'Sales rose 40.7% to 690.2K in Nov 2025, the highest month on record.'"},
        "insights": {"type": "array", "minItems": 2, "maxItems": 5, "items": {"type": "object",
            "required": ["type", "title", "detail", "sentiment"], "properties": {
                "type": {"type": "string", "enum": ["trend", "driver", "detractor", "outlier", "forecast", "concentration", "risk"]},
                "title": {"type": "string", "description": "At most 8 words, e.g. 'Online drove most of the increase'."},
                "detail": {"type": "string", "description": "At most 28 words with the exact figures."},
                "value": {"type": "string", "description": "The single key figure, plain text without marks, e.g. 'up 129.7K' or '42.9%'."},
                "sentiment": {"type": "string", "enum": ["good", "bad", "neutral"],
                              "description": "Good or bad for the business (a cost or discount rising is bad)."}}}},
        "actions": {"type": "array", "maxItems": 3, "items": {"type": "string"},
                    "description": "Concrete actions, each at most 16 words, starting with a verb."},
        "watch": {"type": "array", "maxItems": 2, "items": {"type": "string"}, "description": "Risks to watch, each at most 16 words."},
        "next_questions": {"type": "array", "maxItems": 3, "items": {"type": "string"},
                           "description": "Short follow-up questions to ask of the data."}}},
}


def _items(v, limit: int = 4) -> list[str]:
    v = v if isinstance(v, list) else [v] if v else []
    return [str(x).strip() for x in v if str(x).strip()][:limit]


def _normalise_insight(d: dict) -> dict:
    """Accepts the tool format or the older JSON format and returns one shape."""
    pts = []
    for p in d.get("insights") or []:
        if isinstance(p, dict) and p.get("title"):
            pts.append({"type": str(p.get("type") or "trend"), "title": str(p["title"]).strip(),
                        "detail": str(p.get("detail") or "").strip(), "value": str(p.get("value") or "").strip(),
                        "sentiment": p.get("sentiment") if p.get("sentiment") in ("good", "bad", "neutral") else "neutral"})
    return {"summary": str(d.get("headline") or d.get("summary") or "").strip(), "insights": pts[:5],
            "recommendations": _items(d.get("actions") or d.get("recommendations"), 3),
            "risks": _items(d.get("watch") or d.get("risks"), 2), "next_questions": _items(d.get("next_questions"), 3)}


def _salvage(text: str) -> dict:
    """A cut-off or malformed JSON reply: recover the fields that are complete, never show raw JSON."""
    d = parse_json(text)
    if d:
        return d
    out = {}
    m = re.search(r'"(?:headline|summary)"\s*:\s*"((?:[^"\\]|\\.)*)"', text or "")
    if m:
        out["headline"] = json.loads(f'"{m.group(1)}"')
    for key in ("actions", "recommendations", "watch", "risks", "next_questions"):
        m = re.search(rf'"{key}"\s*:\s*\[(.*?)\]', text or "", re.S)
        if m:
            out[key] = [json.loads(f'"{x}"') for x in re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))]
    if not out and text and not text.lstrip().startswith("{"):
        out["headline"] = text.strip().split("\n")[0][:300]
    return out


# ------------------------------------------------------------------ accuracy check
_NUM = re.compile(r"(?<![\w.])[-+−]?\d[\d,]*(?:\.\d+)?\s?(?:%|[KMB]\b|pts\b)?")
_SCALE = {"K": 1e3, "M": 1e6, "B": 1e9}


def _num_tokens(text: str) -> list[tuple[float, int, str]]:
    """(value, decimals, unit) for each figure in a text; unit is '%', 'K', 'M', 'B', 'pts' or ''."""
    out = []
    for tok in _NUM.findall(strip_marks(text)):
        t = tok.replace(",", "").replace("−", "-").replace(" ", "").lstrip("+")
        unit = next((u for u in ("pts", "%", "K", "M", "B") if t.endswith(u)), "")
        core = t[: len(t) - len(unit)] if unit else t
        try:
            v = float(core)
        except ValueError:
            continue
        out.append((abs(v), len(core.split(".")[1]) if "." in core else 0, unit))
    return out


def _fact_values(facts) -> list[float]:
    """Every number the facts contain, in the scales a writer might quote it in."""
    vals = set()

    def add(v: float):
        v = abs(v)
        vals.update({v, v * 100, v / 1e3, v / 1e6, v / 1e9})

    def walk(x):
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, (int, float)):
            if np.isfinite(x):
                add(float(x))
        elif isinstance(x, str):
            for v, _, unit in _num_tokens(x):
                add(v * _SCALE.get(unit, 1))
                vals.add(v)
                if unit in ("%", "pts"):
                    vals.add(v / 100)
        elif isinstance(x, dict):
            for y in x.values():
                walk(y)
        elif isinstance(x, (list, tuple)):
            for y in x:
                walk(y)
    walk(facts)
    return sorted(vals)


def _supported(text: str, known: list[float]) -> bool:
    """True when every figure in the text is a number from the facts (allowing the writer's rounding)."""
    import bisect
    for v, dec, unit in _num_tokens(text):
        if dec == 0 and v <= 12 and unit == "":          # counts like 'top 3', '2 in every 5', months
            continue
        if unit == "" and dec == 0 and 1900 <= v <= 2100:  # years
            continue
        tol = max(0.5 * 10 ** -dec, abs(v) * 0.002)       # what rounding to the written precision allows
        i = bisect.bisect_left(known, v - tol)
        if not (i < len(known) and known[i] <= v + tol):
            return False
    return True


def check_insight(data: dict, facts: dict, question: str = "", fallback_headline: str = "") -> dict:
    """Removes statements whose figures are not in the computed facts, so a misread or invented number never shows."""
    known = _fact_values([facts, question])
    removed = 0
    if data.get("summary") and not _supported(data["summary"], known):
        removed += 1
        data["summary"] = fallback_headline or ""
    keep = []
    for p in data.get("insights") or []:
        if all(_supported(p.get(k, ""), known) for k in ("title", "detail", "value")):
            keep.append(p)
        else:
            removed += 1
    data["insights"] = keep
    for key in ("recommendations", "risks", "next_questions"):
        ok = [x for x in data.get(key) or [] if _supported(x, known)]
        removed += len(data.get(key) or []) - len(ok)
        data[key] = ok
    data["checked"] = {"removed": removed}
    return data


def business_insight(question: str, res: dict, model: str | None = None) -> dict:
    facts = answer_facts(res)
    msg = chat([{"role": "user", "content": f"Question: {question}\n\nFacts (JSON):\n{json.dumps(facts, default=str)[:9000]}"}],
               system=SUMMARY_SYSTEM, task="insight", model=model, max_tokens=1400, timeout=40,
               tools=[INSIGHT_TOOL], tool_choice={"type": "tool", "name": "submit_insight"}, deadline=time.time() + 45)
    use = next((u for u in msg["tool_uses"] if u["name"] == "submit_insight"), None)
    data = _normalise_insight(use["input"] if use else _salvage(msg["text"]))
    data = check_insight(data, facts, question, fallback_headline=str(res.get("headline") or ""))
    if not data["summary"]:
        data["summary"] = "Claude couldn't summarise this result. The figures above are complete."
    data["model"] = msg["_model"]
    return data


# ------------------------------------------------------------------ translation (Bengali, Hindi)
LANGS = {"bn": "Bengali (Bangla)", "hi": "Hindi"}
TRANSLATE_SYSTEM = (
    "You translate business-analytics insights from English into {lang} for business people in India. "
    "Write natural, simple, everyday {lang} that a shop owner or manager reads easily, not a literal word-for-word rendering. "
    "Keep every number exactly as written, in Western digits (0-9), with its unit: 12.3%, 690.2K, 4.97M, 2,378. "
    "Never convert, round, recompute or drop a number, and never write numbers in words. "
    "Keep names from the data (products, regions, channels, columns, people) as they are in English. "
    "Keep the markers: {{good:...}} and {{bad:...}} wrap the same figure-and-direction phrase in the translation "
    "(e.g. {{good:up 12.3%}} becomes the {lang} for 'up 12.3%' inside {{good:...}}), and **...** wraps the same item. "
    "Return one translation per input, in the same order. Call submit_translation once.")
TRANSLATE_TOOL = {
    "name": "submit_translation", "description": "Submit the translations, one per input text, same order.",
    "input_schema": {"type": "object", "required": ["translations"],
                     "properties": {"translations": {"type": "array", "items": {"type": "string"}}}},
}
_TCACHE: dict[str, str] = {}


def _figures(text: str) -> list[float]:
    return sorted(round(v, 6) for v, _, _ in _num_tokens(text))


def _faithful(src: str, out: str) -> bool:
    """A translation keeps every figure of the original and the same good/bad marks."""
    marks = lambda t: sorted(re.findall(r"\{\{(good|bad):", t or ""))  # noqa: E731
    return bool(out and out.strip()) and _figures(src) == _figures(out) and marks(src) == marks(out)


def translate(texts: list[str], lang: str, model: str | None = None) -> dict:
    """Translates insight texts, keeping figures and colour marks; any text that loses a figure stays in English."""
    if lang not in LANGS:
        raise ValueError("Choose Bengali (bn) or Hindi (hi).")
    key = lambda t: f"{lang}:{hashlib.sha256(t.encode()).hexdigest()}"  # noqa: E731
    out = [_TCACHE.get(key(t)) if t.strip() else t for t in texts]
    todo = [i for i, t in enumerate(out) if t is None]
    kept_english, used = 0, None
    for attempt in range(2):                                  # a second try for anything that lost a figure
        if not todo:
            break
        nxt = []
        for start in range(0, len(todo), 40):
            idx = todo[start:start + 40]
            batch = [texts[i] for i in idx]
            msg = chat([{"role": "user", "content": json.dumps({"texts": batch}, ensure_ascii=False)}],
                       system=TRANSLATE_SYSTEM.replace("{lang}", LANGS[lang]), task="fast", model=model,
                       max_tokens=min(8000, 400 + sum(len(t) for t in batch) * 3), timeout=60,
                       tools=[TRANSLATE_TOOL], tool_choice={"type": "tool", "name": "submit_translation"},
                       deadline=time.time() + 70)
            used = msg["_model"]
            use = next((u for u in msg["tool_uses"] if u["name"] == "submit_translation"), None)
            got = (use or {}).get("input", {}).get("translations") or []
            for j, i in enumerate(idx):
                t = str(got[j]) if j < len(got) else ""
                if _faithful(texts[i], t):
                    out[i] = t
                    _TCACHE[key(texts[i])] = t
                else:
                    nxt.append(i)
        todo = nxt
    for i in todo:                                            # never show a translation with a changed number
        out[i] = texts[i]
        kept_english += 1
    if len(_TCACHE) > 20000:
        for k in list(_TCACHE)[:5000]:
            _TCACHE.pop(k, None)
    return {"texts": out, "lang": lang, "kept_english": kept_english, "model": used}


def summarize(question: str, res: dict) -> str:
    return business_insight(question, res)["summary"]


# ------------------------------------------------------------------ 2. fallback router
ROUTER_SYSTEM = (
    "You route questions for a data-analysis engine. The engine understands short, concrete questions such as: "
    "'total revenue', 'revenue by region', 'top 5 customers by profit in 2024', 'monthly sales trend', "
    "'compare revenue 2023 vs 2024', 'why did revenue drop last month', 'forecast sales for next 6 months', "
    "'any anomalies in orders', 'show orders where discount above 0.2', 'summarize sales'. "
    "Given the user's question and the available tables, reply with a single JSON object and nothing else:\n"
    '{"action": "analysis", "question": "<one rewritten question using exact column/table names>"}  when one '
    "engine question answers it, or\n"
    '{"action": "chat"}  when it needs explanation, several analyses, advice or general discussion.')


def route(question: str, catalog, history: list | None = None) -> dict:
    ctx = schema_context(catalog, max_values=5)
    content = (f"Tables:\n{ctx}\n\n" + (f"Previous question: {history[-1]}\n" if history else "") + f"Question: {question}")
    out = parse_json(chat([{"role": "user", "content": content}], system=ROUTER_SYSTEM, task="fast",
                          max_tokens=150, timeout=15, deadline=time.time() + 20)["text"])
    if out.get("action") == "analysis" and str(out.get("question") or "").strip():
        return {"action": "analysis", "question": str(out["question"]).strip()[:300]}
    return {"action": "chat"}


# ------------------------------------------------------------------ 3. AI chat with the engine as a tool
CHAT_SYSTEM = (
    "You are the AI analyst inside Data Insights powered by Halsa. You help business users understand their data.\n"
    "You have a tool, run_analysis, that runs a question on the user's real data with the platform's own engine and "
    "returns exact results. Rules:\n"
    "- Any number you state must come from run_analysis results or the table description below. Never invent, "
    "estimate or round figures differently; if you can't get a number, say so.\n"
    "- Call run_analysis with short concrete questions (e.g. 'revenue by region', 'monthly profit trend in 2024', "
    "'top 5 products by quantity'). Use as few calls as needed (at most 4).\n"
    "- Answer in clear business language: a direct answer first, then 2-5 short bullet points with the evidence, "
    "then a suggested next question if useful. Use **bold** for key figures. Keep it under 220 words.\n"
    "- If the question is not about the data, answer briefly without calling the tool.\n\nAvailable data:\n{schema}")

DEEP_EXTRA = (
    "\n\nDEEP ANALYSIS MODE: the user wants a thorough answer. Look at the question from several angles with "
    "run_analysis (the overall trend, the breakdown by the main categories, what drove the change, anomalies, and a "
    "forecast when it helps; up to 6 calls). Then answer with: a direct answer, the key evidence as bullets, 2-3 "
    "recommended actions, and risks to watch. Keep it under 400 words.")

RUN_ANALYSIS_TOOL = {
    "name": "run_analysis",
    "description": "Run one analysis question on the user's data and get exact results (headline, KPIs, insights, "
                   "result table). Use short, concrete questions with the table's column names.",
    "input_schema": {"type": "object", "properties": {
        "question": {"type": "string", "description": "A short, concrete analysis question."}}, "required": ["question"]}}
TOOLS = [RUN_ANALYSIS_TOOL]


def ai_chat(question: str, catalog, run_tool, history: list | None = None, max_calls: int | None = None,
            model: str | None = None, deep: bool = False, budget: float = 55) -> dict:
    """Returns {"answer": markdown, "analyses": [(question, result_dict), ...], "model": name}."""
    task = "deep" if deep else "chat"
    max_calls = max_calls or (6 if deep else 4)
    system = CHAT_SYSTEM.replace("{schema}", schema_context(catalog)) + (DEEP_EXTRA if deep else "")
    msgs: list[dict] = []
    for h in (history or [])[-4:]:
        msgs += [{"role": "user", "content": h}, {"role": "assistant", "content": "Noted."}]
    msgs.append({"role": "user", "content": question})
    analyses, used = [], None
    deadline = time.time() + budget
    for _ in range(max_calls + 1):
        late = deadline - time.time() < 15        # keep time for the final answer
        m = chat(msgs, system=system, task=task, model=used or model,
                 tools=TOOLS if len(analyses) < max_calls and not late else None,
                 max_tokens=1600 if deep else 1000, timeout=45, deadline=deadline)
        used = m["_model"]
        if not m["tool_uses"]:
            return {"answer": m["text"], "analyses": analyses, "model": used}
        msgs.append({"role": "assistant", "content": m["content"]})
        results = []
        for tu in m["tool_uses"]:
            q = str(tu["input"].get("question") or "").strip()
            if q and len(analyses) < max_calls:
                emit = EMIT.get()
                if emit:
                    emit({"type": "step", "question": q})
                res = run_tool(q)
                analyses.append((q, res))
                if emit:
                    emit({"type": "analysis", "question": q, "result": res})
                payload = answer_facts(res)
            else:
                payload = {"error": "No question given or call limit reached."}
            results.append({"type": "tool_result", "tool_use_id": tu["id"], "content": json.dumps(payload, default=str)[:8000]})
        msgs.append({"role": "user", "content": results})
    return {"answer": "I couldn't finish the analysis in time. Try a more specific question.", "analyses": analyses,
            "model": used}
