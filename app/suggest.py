"""Suggested questions, generated from each table's schema (and the last answer)."""
from __future__ import annotations


def _short(c: str) -> str:
    return c.replace("_", " ")


def suggestions_for(table, last_plan=None, k: int = 6) -> list[str]:
    p = table.profile
    m = p["primary_measure"]
    ms = p["measures"]
    dims = [d for d in p["dimensions"] if 2 <= p["columns"][d]["nunique"] <= 40]
    hc = [d for d in p["dimensions"] if p["columns"][d]["nunique"] > 8] + [c for c, i in p["columns"].items() if i["role"] == "id" and i["nunique"] < 5000 and "name" in c.lower()]
    has_date = bool(p["dates"])
    out: list[str] = []
    if last_plan is not None and last_plan.table == table.name:
        i = last_plan.intent
        lm = _short(last_plan.measures[0]) if last_plan.measures else (m and _short(m))
        used = set(last_plan.dimensions)
        other_dims = [d for d in dims if d not in used]
        if i in ("breakdown", "top_n") and other_dims:
            out.append(f"now by {_short(other_dims[0])}")
        if i in ("breakdown", "top_n", "aggregate") and has_date and lm:
            out.append(f"{lm} trend over time")
        if i == "trend" and lm:
            out.append(f"forecast {lm} for next 6 months")
            out.append(f"any anomalies in {lm}?")
        if i in ("trend", "aggregate") and dims and lm:
            out.append(f"{lm} trend by {_short(dims[0])}")
        if i == "breakdown" and last_plan.dimensions:
            vals = p["columns"][last_plan.dimensions[0]].get("top_values", [])
            if len(vals) >= 2:
                out.append(f"compare {vals[0]} vs {vals[1]}")
        if lm and i != "correlation":
            out.append(f"what drives {lm}?")
    if m:
        sm = _short(m)
        if dims:
            out.append(f"{sm} by {_short(dims[0])}")
        if hc:
            out.append(f"top 5 {_short(hc[0])} by {sm}")
        elif len(dims) > 1:
            out.append(f"which {_short(dims[1])} has the highest {sm}?")
        if has_date:
            out.append(f"monthly {sm} trend")
            out.append(f"forecast {sm} for next 6 months")
        if len(ms) > 1:
            out.append(f"relationship between {_short(ms[-1] if ms[-1] != m else ms[0])} and {sm}")
        out.append(f"distribution of {sm}")
        if has_date:
            out.append(f"any anomalies in {sm}?")
    out.append(f"summarize {table.name}")
    seen, uniq = set(), []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq[:k]
