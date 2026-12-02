"""Turns a question into an executable QueryPlan: ML intent + extracted entities + a few sanity rules
+ conversation memory (so follow-ups like "now by category" work)."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from .entities import extract
from .intent_model import model

GRAIN_FULL = {"D": "day", "W": "week", "M": "month", "Q": "quarter", "Y": "year"}
NEEDS_MEASURE = {"aggregate", "breakdown", "top_n", "trend", "compare", "distribution", "anomaly", "forecast", "correlation"}
FOLLOW_UP = re.compile(r"^\s*(and|now|what about|how about|same|also|only|then|instead|but)\b", re.I)


@dataclass
class QueryPlan:
    question: str
    masked: str
    intent: str
    confidence: float
    alternatives: list
    table: str | None = None
    group: str | None = None
    measures: list = field(default_factory=list)
    dimensions: list = field(default_factory=list)
    date_col: str | None = None
    filters: dict = field(default_factory=dict)
    agg: str = "sum"
    n: int = 5
    direction: str = "top"
    grain: str | None = None
    time_range: dict | None = None
    years: list = field(default_factory=list)
    horizon: tuple | None = None
    conditions: list = field(default_factory=list)  # (column, op, value)
    notes: list = field(default_factory=list)

    def to_json(self) -> dict:
        d = asdict(self)
        d["filters"] = {k: [str(v) for v in vs] for k, vs in self.filters.items()}
        return d


def parse(question: str, catalog, context: dict | None = None, force_intent: str | None = None) -> QueryPlan:
    context = context or {}
    last: QueryPlan | None = context.get("last_plan")
    pinned = context.get("pinned_table") if context.get("pinned_table") in catalog.tables else None
    if last and pinned and last.table != pinned:
        last = None  # user switched tables in the UI: forget the old thread
    ex = extract(question, catalog, context_table=pinned or (last.table if last else None))
    intent, conf, ranked = model.predict(ex.masked)
    if force_intent:
        intent, conf = force_intent, 1.0

    plan = QueryPlan(question=question, masked=ex.masked, intent=intent, confidence=round(conf, 3),
                     alternatives=[(i, round(p, 3)) for i, p in ranked], table=ex.table, group=ex.group,
                     measures=list(ex.measures), dimensions=list(ex.dimensions), filters=dict(ex.filters),
                     grain=ex.grain, time_range=ex.time_range, years=ex.years, horizon=ex.horizon)
    plan.agg = ex.agg or "sum"
    plan.direction = ex.direction or "top"
    found_anything = ex.measures or ex.dimensions or ex.filters or ex.table_explicit or ex.group
    is_follow = bool(FOLLOW_UP.match(question)) or (not found_anything and len(question.split()) <= 3)

    # ---- follow-ups that only change a filter / measure keep the previous analysis
    follow_re = bool(FOLLOW_UP.match(question))
    if last and follow_re and not force_intent and last.intent not in ("help", "list_tables", "describe"):
        rest = [w for w in ex.masked.split() if w not in {"and", "now", "what", "about", "how", "same", "also", "only",
                                                          "then", "instead", "but", "for", "in", "the", "with", "of", "show",
                                                          "me", "please", "?", "by", "just", "to"}]
        if all(w.isupper() for w in rest):
            conf = max(conf, 0.9)
            intent, plan.intent, plan.confidence = last.intent, last.intent, conf
            if "DIM" not in rest:
                plan.dimensions = plan.dimensions or list(last.dimensions)
            elif last.intent in ("aggregate", "overview"):
                plan.intent = intent = "breakdown"

    # ---- conversation memory
    if last and not ex.table_explicit and not ex.group:
        same_table = plan.table == last.table or plan.table is None
        if same_table and not is_follow and not plan.measures and plan.intent in NEEDS_MEASURE and last.measures \
                and not ex.filters and intent != "aggregate":
            plan.measures = list(last.measures)  # "top 5 customers" right after a profit question -> profit
        if same_table and is_follow:
            plan.table = last.table
            if not plan.measures and (follow_re or plan.intent != "overview"):
                plan.measures = list(last.measures)
            if follow_re and not plan.filters and not re.search(r"\b(all|overall|everything|ever)\b", question, re.I):
                plan.filters = dict(last.filters)
            if follow_re and not plan.time_range and not plan.years:
                plan.time_range, plan.years = last.time_range, list(last.years)
            if not plan.dimensions and plan.intent in ("breakdown", "top_n") and last.dimensions:
                plan.dimensions = list(last.dimensions)

    if plan.table is None and catalog.tables and not plan.group:
        plan.table = pinned or (last.table if last and last.table in catalog.tables else
                                max(catalog.tables.values(), key=lambda t: len(t.df)).name)

    t = catalog.get(plan.table) if plan.table else None
    if t is None:
        return plan
    prof = t.profile
    plan.date_col = ex.date_cols[0] if ex.date_cols else (prof["dates"][0] if prof["dates"] else None)
    low = question.lower()

    # ---- low confidence: fall back on entity shape
    if conf < 0.30 and not force_intent:
        if plan.measures and plan.dimensions:
            plan.intent = "breakdown"
        elif plan.measures and plan.date_col and plan.grain:
            plan.intent = "trend"
        elif plan.measures:
            plan.intent = "aggregate"
        else:
            plan.intent = "overview"
        plan.notes.append("I wasn't fully sure what you meant, so I picked the closest analysis. "
                          "Use “Fix” if it's wrong — I'll learn from it.")

    # ---- sanity rules
    i = plan.intent
    if i == "aggregate" and plan.dimensions and re.search(r"\b(by|per|each|wise|across|split)\b", low):
        plan.intent = i = "breakdown"
    if i == "aggregate" and plan.grain and plan.date_col:
        plan.intent = i = "trend"
    if i == "trend" and not plan.date_col:
        year_dim = next((d for d in prof["dimensions"] if re.search(r"year|month|quarter|period", d, re.I)), None)
        if year_dim:
            plan.dimensions = [year_dim]
            plan.intent = i = "breakdown"
        else:
            plan.notes.append("This table has no date column, so I showed a breakdown instead of a trend.")
            plan.intent = i = "breakdown"
    if i == "forecast" and not plan.date_col:
        plan.notes.append("Forecasting needs a date column, and this table has none.")
        plan.intent = i = "overview"
    if i == "correlation" and len(prof["measures"]) < 2:
        plan.intent = i = "distribution"
    if i == "compare" and plan.time_range and plan.time_range.get("type") == "prev" and not plan.years:
        # "are we doing better than last year" -> this year-to-date vs the same dates last year
        tr = plan.time_range
        plan.time_range = {"type": "this", "unit": tr["unit"], "label": f"this {GRAIN_FULL[tr['unit']]}", "vs_prev": True}
    if i == "compare":
        multi = [c for c, v in plan.filters.items() if len(v) >= 2]
        if not multi and len(plan.years) < 2 and not plan.dimensions and len(plan.measures) < 2:
            if plan.time_range and plan.date_col:
                pass
            elif prof["dimensions"]:
                plan.intent = i = "breakdown"

    # ---- defaults
    if re.search(r"\b(aov|order value|basket size|ticket size|average order|avg order)\b", low) and prof["primary_measure"]:
        plan.measures = plan.measures or [prof["primary_measure"]]
        plan.agg = "mean" if not ex.agg or ex.agg in ("mean", "sum") else plan.agg
    count_words = re.search(r"\b(how many|number of|count|no of)\b", low)
    if i == "aggregate" and not plan.measures and plan.dimensions and count_words:
        plan.agg = "nunique"  # "how many customers do we have" -> distinct customers
    if i in ("top_n", "breakdown") and not plan.dimensions and plan.grain and plan.date_col:
        plan.dimensions = [f"{plan.date_col} ({ {'D': 'day', 'W': 'week', 'M': 'month', 'Q': 'quarter', 'Y': 'year'}[plan.grain] })"]
    if i in NEEDS_MEASURE and not plan.measures:
        is_count = plan.agg in ("count", "nunique") or count_words or \
            (ex.table_explicit and i in ("trend", "breakdown", "top_n", "compare", "aggregate")
             and ex.agg not in ("mean", "median", "max", "min"))
        if is_count:
            plan.agg = "nunique" if plan.dimensions and plan.agg == "nunique" else "count"
        elif prof["primary_measure"]:
            plan.measures = [prof["primary_measure"]]
            if i not in ("distribution",):
                plan.notes.append(f"No measure was named, so I used **{prof['primary_measure']}**.")
        else:
            plan.agg = "count"
    if i in ("breakdown", "top_n") and not plan.dimensions:
        # a filter column with several values doubles as the breakdown dimension
        multi = [c for c, v in plan.filters.items() if len(v) >= 2]
        if multi:
            plan.dimensions = [multi[0]]
        elif prof["dimensions"]:
            plan.dimensions = [prof["dimensions"][0]]
            plan.notes.append(f"No category was named, so I grouped by **{prof['dimensions'][0]}**.")
    if i == "top_n":
        if ex.top_n:
            plan.n = ex.top_n
        elif re.search(r"\b(who is|which \w+ (has|is|had|was|made|generated|sold|performs?))\b", low) or \
                re.search(r"\bthe (top|best|worst|highest|lowest)\b(?! \d)", low) and not re.search(r"\b(top|bottom) \w+s\b", low):
            plan.n = 1
        elif (m1 := re.search(r"\b(which|what|wich|top|best|worst|biggest|highest|lowest|largest|smallest)\s+([a-z_]+)\b", low)) \
                and not m1.group(2).endswith(("s", "ing")) and m1.group(2) not in ("is", "are", "was", "the", "do", "does", "did"):
            plan.n = 1
        else:
            plan.n = 5
    elif ex.top_n:
        plan.n = ex.top_n
    # rates/percentages are averaged, never summed
    from ..analytics.common import is_pct_col
    if not ex.agg and plan.measures and is_pct_col(plan.measures[0], t.df[plan.measures[0]]):
        plan.agg = "mean"
    if plan.agg in ("max", "min") and i in ("breakdown", "top_n", "trend"):
        plan.agg = "sum"  # "highest sales by region" means rank the sums
    # numeric conditions: "sales above 500", "discount less than 0.2"
    m = re.search(r"\b(above|over|greater than|more than|at least|exceeding|>=|>|below|under|less than|at most|<=|<)\s*\$?\s*([\d,]*\.?\d+)\s*(k|m)?\b", low)
    if m and (plan.measures or prof["primary_measure"]):
        word = m.group(1)
        op = ">=" if word in ("at least", ">=") else "<=" if word in ("at most", "<=") else \
            "<" if word in ("below", "under", "less than", "<") else ">"
        val = float(m.group(2).replace(",", "")) * {"k": 1e3, "m": 1e6}.get(m.group(3) or "", 1)
        col = plan.measures[0] if plan.measures else prof["primary_measure"]
        plan.conditions.append((col, op, val))
    if i == "show_rows" and ex.numbers and not ex.top_n and not plan.conditions:
        plan.n = int(ex.numbers[0]) if ex.numbers[0] < 1000 else 50
    return plan
