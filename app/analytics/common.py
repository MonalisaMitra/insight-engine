"""Shared helpers: number formatting, filtering, time grains, result container."""
from __future__ import annotations

import contextvars
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

AGG_LABEL = {"sum": "Total", "mean": "Average", "median": "Median", "max": "Max", "min": "Min",
             "count": "Count", "nunique": "Distinct"}
GRAIN_RULE = {"D": "D", "W": "W-MON", "M": "MS", "Q": "QS", "Y": "YS"}
GRAIN_NAME = {"D": "day", "W": "week", "M": "month", "Q": "quarter", "Y": "year"}
PCT_PAT = re.compile(r"(rate|pct|percent|ratio|share|discount|margin %|conversion)", re.I)
# measures where a fall is good news (a cost or a churn rate going down)
LOWER_BETTER = re.compile(r"(cost|expense|discount|churn|return|refund|complaint|defect|delay|cancel|lead.?time|"
                          r"days.?to|bounce|error|loss|debt|overdue|backlog|attrition)", re.I)
# +1 when higher is better for the measure being analysed, -1 when lower is better (set per analysis)
POLARITY: contextvars.ContextVar[int] = contextvars.ContextVar("polarity", default=1)


@dataclass
class Result:
    headline: str = ""
    insights: list[str] = field(default_factory=list)
    kpis: list[dict] = field(default_factory=list)
    charts: list[dict] = field(default_factory=list)
    table: dict | None = None
    notes: list[str] = field(default_factory=list)
    filters_applied: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {"headline": self.headline, "insights": self.insights, "kpis": self.kpis, "charts": self.charts,
                "table": self.table, "notes": self.notes, "filters_applied": self.filters_applied}


# ------------------------------------------------------------------ formatting
def is_pct_col(col: str | None, s: pd.Series | None = None) -> bool:
    if not col or not PCT_PAT.search(col):
        return False
    if s is not None and len(s.dropna()):
        return float(s.abs().max()) <= 1.5
    return False


def fmt(v, pct: bool = False) -> str:
    if v is None or (isinstance(v, float) and (np.isnan(v) or np.isinf(v))):
        return "–"
    if pct:
        return f"{v * 100:.1f}%"
    a = abs(v)
    if a >= 1e9:
        return f"{v / 1e9:.2f}B"
    if a >= 1e6:
        return f"{v / 1e6:.2f}M"
    if a >= 1e4:
        return f"{v / 1e3:.1f}K"
    if a >= 100 or float(v).is_integer():
        return f"{v:,.0f}"
    if a >= 1:
        return f"{v:,.2f}"
    return f"{v:.3g}"


def pct(a: float, b: float) -> float | None:
    if b is None or b == 0 or pd.isna(b) or pd.isna(a):
        return None
    return (a - b) / abs(b)


def plural_unit(n: int, unit: str) -> str:
    return f"{n} {unit}" if n == 1 else f"{n} {unit}s"


def polarity_of(measure: str | None, table=None) -> int:
    """+1 if a rise in this measure is good for the business, -1 if a fall is (the connection's rules win)."""
    dirs = getattr(table, "directions", None) or {}
    if measure and measure in dirs:
        return dirs[measure]
    return -1 if measure and LOWER_BETTER.search(str(measure)) else 1


def sentiment(change: float | None, polarity: int | None = None) -> str:
    """good / bad / neutral for a change, given whether higher is better."""
    if change is None or not np.isfinite(change) or abs(change) < 1e-12:
        return "neutral"
    return "good" if change * (polarity if polarity is not None else POLARITY.get()) > 0 else "bad"


def tone(text, sent: str) -> str:
    """Mark a figure for display: {{good:...}} green bold, {{bad:...}} red bold, anything else plain bold.
    The front end, e-mails and exports all understand this mark; strip_marks removes it for plain text."""
    return f"{{{{{sent}:{text}}}}}" if sent in ("good", "bad") else f"**{text}**"


MARK = re.compile(r"\{\{(good|bad):(.+?)\}\}")


def strip_marks(s) -> str:
    return MARK.sub(r"\2", str(s or "")).replace("**", "")


def change_words(p: float | None, polarity: int | None = None, mark: bool = True) -> str:
    """A change in plain words, e.g. 'up 12.3%' / 'down 4.0%' / 'unchanged', coloured by whether it is good news."""
    if p is None or not np.isfinite(p):
        return "n/a"
    if abs(p) < 0.0005:
        return "unchanged"
    txt = f"{'up' if p > 0 else 'down'} {abs(p) * 100:.1f}%"
    return tone(txt, sentiment(p, polarity)) if mark else txt


def in_every(share: float) -> str:
    """A share in everyday words: 0.42 -> 'about 2 in every 5', 0.97 -> 'almost all of it'."""
    if share is None or not np.isfinite(share) or share <= 0:
        return "none of it"
    if share >= 0.95:
        return "almost all of it"
    if share < 0.05:
        return "a very small part"
    def rank(nd):                                   # simplest fraction within 3 points, else the closest one
        err = abs(nd[0] / nd[1] - share)
        return (0, nd[1]) if err <= 0.03 else (1, err)
    best = min(((round(share * d), d) for d in (2, 3, 4, 5, 10) if round(share * d) >= 1), key=rank)
    n, d = best
    return f"about {n} in every {d}"


def pts_words(d: float | None, polarity: int | None = None, mark: bool = True) -> str:
    """A change in a rate (8.2% -> 8.8%) in percentage points, which is how people read rates."""
    if d is None or not np.isfinite(d):
        return "n/a"
    if abs(d) < 0.0005:
        return "unchanged"
    txt = f"{'up' if d > 0 else 'down'} {abs(d) * 100:.1f} percentage points"
    return tone(txt, sentiment(d, polarity)) if mark else txt


def times_words(p: float | None) -> str:
    """Large % changes in everyday words: +124% -> ' (about 2.2 times)', -60% -> ' (less than half)'."""
    if p is None or not np.isfinite(p):
        return ""
    if p >= 0.9:
        return f" (about {1 + p:.1f} times)"
    if p <= -0.5:
        return " (less than half)" if p < -0.5 else " (half)"
    return ""


def fmt_change(p: float | None, polarity: int | None = None, mark: bool = True) -> str:
    """A % change for a sentence: 'up 12.3%', green or red by whether it is good for the measure analysed."""
    return change_words(p, polarity, mark)


def chart_caption(spec: dict, polarity: int | None = None) -> str:
    """One plain sentence that reads the chart for you, computed from the numbers it plots."""
    pf = spec.get("format") == "percent"
    labels = [str(x) for x in spec.get("labels") or []]
    series = [x for x in spec.get("series") or [] if not x.get("style")]
    if not labels or not series or spec.get("type") not in ("bar", "hbar", "line"):
        return ""
    sr = series[0]
    pts = [(lab, float(v)) for lab, v in zip(labels, sr.get("data") or []) if v is not None and np.isfinite(float(v))]
    if len(pts) < 2:
        return ""
    name = sr.get("name") or "The value"
    if spec["type"] == "line":
        (l0, v0), (l1, v1) = pts[0], pts[-1]
        hi = max(pts, key=lambda t: t[1])
        if pf:
            d = v1 - v0
            move = ("stayed the same" if abs(d) < 0.0005 else
                    tone(f"{'rose' if d > 0 else 'fell'} {abs(d) * 100:.1f} percentage points", sentiment(d, polarity)))
            txt = f"{name} {move}, from {fmt(v0, pf)} in {l0} to {fmt(v1, pf)} in {l1}"
        else:
            ch = pct(v1, v0)
            txt = (f"{name} went from {fmt(v0)} in {l0} to **{fmt(v1)}** in {l1}"
                   + (f", {change_words(ch, polarity)} overall{times_words(ch)}" if ch is not None else ""))
        if hi[0] not in (l0, l1):
            txt += f"; the peak was {fmt(hi[1], pf)} in {hi[0]}"
        return txt + "."
    ranked = sorted(pts, key=lambda t: -t[1])
    (top, tv), (low, lv) = ranked[0], ranked[-1]
    txt = f"**{top}** is highest at **{fmt(tv, pf)}**"
    tot = sum(v for _, v in pts)
    if not pf and all(v >= 0 for _, v in pts) and tot > 0 and len(pts) >= 3:
        txt += f" ({tv / tot:.0%} of the {len(pts)} shown, {in_every(tv / tot)})"
    txt += f"; **{low}** is lowest at {fmt(lv, pf)}"
    if not pf and lv > 0 and tv / lv >= 2:
        txt += f", so {top} is about **{tv / lv:.1f} times** {low}"
    return txt + "."


def measure_label(measure: str | None, agg: str) -> str:
    if not measure or agg == "count":
        return "Number of records" if not measure else f"Count of {measure}"
    return f"{AGG_LABEL.get(agg, agg.title())} {measure}"


def b(x) -> str:
    return f"**{x}**"


def to_native(v):
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else round(float(v), 4)
    if isinstance(v, (pd.Timestamp,)):
        return str(v.date()) if v.hour == 0 and v.minute == 0 else str(v)
    if v is pd.NaT or (isinstance(v, float) and np.isnan(v)):
        return None
    return v


def df_to_table(df: pd.DataFrame, limit: int = 200) -> dict:
    df = df.head(limit)
    return {"columns": [str(c) for c in df.columns],
            "rows": [[to_native(v) for v in row] for row in df.itertuples(index=False, name=None)]}


# ------------------------------------------------------------------ aggregation
def aggregate(series_or_df, measure: str | None, agg: str):
    if agg == "count" or measure is None:
        return len(series_or_df) if not hasattr(series_or_df, "size") or isinstance(series_or_df, pd.DataFrame) else series_or_df.size
    s = series_or_df[measure] if isinstance(series_or_df, pd.DataFrame) else series_or_df
    return getattr(s, agg)() if agg != "nunique" else s.nunique()


def group_agg(df: pd.DataFrame, by, measure: str | None, agg: str) -> pd.Series:
    g = df.groupby(by, observed=True, dropna=True)
    if agg == "count" or measure is None:
        return g.size()
    if agg == "nunique":
        return g[measure].nunique()
    return g[measure].agg(agg)


# ------------------------------------------------------------------ time
def auto_grain(dates: pd.Series, target_points: int = 36) -> str:
    d = dates.dropna()
    if d.empty:
        return "M"
    span = (d.max() - d.min()).days
    if span <= 62:
        return "D"
    if span <= 7 * 40:
        return "W"
    if span <= 365 * 5:
        return "M"
    if span <= 365 * 12:
        return "Q"
    return "Y"


def period_label(ts: pd.Timestamp, grain: str) -> str:
    if grain == "M":
        return ts.strftime("%b %Y")
    if grain == "Q":
        return f"{ts.year} Q{(ts.month - 1) // 3 + 1}"
    if grain == "Y":
        return str(ts.year)
    return ts.strftime("%d %b %Y")


def time_series(df: pd.DataFrame, date_col: str, measure: str | None, agg: str, grain: str) -> pd.Series:
    d = df.dropna(subset=[date_col]).set_index(date_col).sort_index()
    rule = GRAIN_RULE[grain]
    kw = {"label": "left", "closed": "left"} if grain == "W" else {}
    if agg == "count" or measure is None:
        s = d.resample(rule, **kw).size()
    elif agg == "nunique":
        s = d[measure].resample(rule, **kw).nunique()
    else:
        s = d[measure].resample(rule, **kw).agg(agg)
    return s


def last_period_partial(df: pd.DataFrame, date_col: str, grain: str, s: pd.Series) -> bool:
    """True if the last bucket covers <90% of its calendar length (e.g. data ends on the 5th of a month)."""
    if len(s) < 3 or grain == "D":
        return False
    last_start = s.index[-1]
    u = pd.Series(df[date_col].dropna().unique()).sort_values()
    step = u.diff().median() if len(u) > 2 else pd.Timedelta(days=1)
    step = step if pd.notna(step) and step > pd.Timedelta(days=1) else pd.Timedelta(days=1)
    end = df[date_col].max() + step - pd.Timedelta(days=1)  # monthly snapshots dated the 1st cover the whole month
    length = {"W": 7, "M": 30.4, "Q": 91.3, "Y": 365.25}[grain]
    return (end - last_start).days + 1 < 0.9 * length


def trim_partial_first(df: pd.DataFrame, date_col: str, grain: str, s: pd.Series) -> pd.Series:
    """Drop the first bucket when the data starts well into it (e.g. a week holding a single day)."""
    if len(s) < 4 or grain == "D":
        return s
    length = {"W": 7, "M": 30.4, "Q": 91.3, "Y": 365.25}[grain]
    covered = (s.index[0] + pd.Timedelta(days=length) - df[date_col].min()).days
    return s.iloc[1:] if covered < 0.9 * length else s


# ------------------------------------------------------------------ filters
def apply_filters(df: pd.DataFrame, plan, prof: dict, skip_cols: set | None = None,
                  skip_years: bool = False, skip_time: bool = False) -> tuple[pd.DataFrame, list[str]]:
    desc = []
    skip_cols = skip_cols or set()
    for col, vals in plan.filters.items():
        if col in skip_cols or col not in df.columns:
            continue
        df = df[df[col].isin(vals)]
        desc.append(f"{col} = {', '.join(map(str, vals))}")
    dc = plan.date_col
    if not skip_time and plan.time_range and dc and dc in df.columns and df[dc].notna().any():
        anchor = df[dc].max()
        tr = plan.time_range
        start = end = None
        unit = tr.get("unit")
        if tr["type"] == "last":
            off = {"D": pd.DateOffset(days=tr["n"]), "W": pd.DateOffset(weeks=tr["n"]), "M": pd.DateOffset(months=tr["n"]),
                   "Q": pd.DateOffset(months=3 * tr["n"]), "Y": pd.DateOffset(years=tr["n"])}[unit]
            start, end = anchor - off, anchor + pd.Timedelta(seconds=1)
        elif tr["type"] in ("this", "prev", "ytd"):
            p = anchor.to_period({"W": "W", "M": "M", "Q": "Q", "Y": "Y", "D": "D"}[unit])
            if tr["type"] == "prev":
                p = p - 1
            start, end = p.start_time, p.end_time
            if tr["type"] == "ytd":
                start, end = pd.Timestamp(anchor.year, 1, 1), anchor + pd.Timedelta(seconds=1)
        elif tr["type"] == "years":
            start, end = pd.Timestamp(tr["start"], 1, 1), pd.Timestamp(tr["end"], 12, 31, 23, 59, 59)
        elif tr["type"] == "month":
            p = pd.Period(year=tr["year"], month=tr["month"], freq="M")
            start, end = p.start_time, p.end_time
        elif tr["type"] == "quarter":
            p = pd.Period(year=tr["year"], quarter=tr["q"], freq="Q")
            start, end = p.start_time, p.end_time
        if start is not None:
            df = df[(df[dc] >= start) & (df[dc] <= end)]
            label = tr.get("label", "")
            rel = tr["type"] in ("last", "this", "prev", "ytd")
            desc.append(f"{label} ({start.date()} → {min(end, anchor).date()})" + (" relative to latest data" if rel else ""))
    if plan.years and not skip_years:
        if dc and dc in df.columns:
            df = df[df[dc].dt.year.isin(plan.years)]
            desc.append(f"year {', '.join(map(str, plan.years))}")
        else:
            ycol = next((c for c in prof["dimensions"] if re.search(r"year", c, re.I)), None)
            if ycol:
                df = df[pd.to_numeric(df[ycol], errors="coerce").isin(plan.years)]
                desc.append(f"{ycol} = {', '.join(map(str, plan.years))}")
    for col, op, val in getattr(plan, "conditions", []) or []:
        if col in df.columns:
            df = df[df[col] > val] if op == ">" else df[df[col] < val] if op == "<" else df[df[col] >= val] if op == ">=" else df[df[col] <= val]
            desc.append(f"{col} {op} {fmt(val)}")
    return df, desc
