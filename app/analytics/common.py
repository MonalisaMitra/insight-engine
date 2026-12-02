"""Shared helpers: number formatting, filtering, time grains, result container."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

AGG_LABEL = {"sum": "Total", "mean": "Average", "median": "Median", "max": "Max", "min": "Min",
             "count": "Count", "nunique": "Distinct"}
GRAIN_RULE = {"D": "D", "W": "W-MON", "M": "MS", "Q": "QS", "Y": "YS"}
GRAIN_NAME = {"D": "day", "W": "week", "M": "month", "Q": "quarter", "Y": "year"}
PCT_PAT = re.compile(r"(rate|pct|percent|ratio|share|discount|margin %|conversion)", re.I)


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


def fmt_change(p: float | None) -> str:
    if p is None:
        return "n/a"
    arrow = "▲" if p > 0 else ("▼" if p < 0 else "■")
    return f"{arrow} {abs(p) * 100:.1f}%"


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
