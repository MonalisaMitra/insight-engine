"""Insight engine: statistics + scoring + sentence templates. No LLM.

Each detector looks at the data and answers one simple question:
  change     -> What happened?          (this period vs previous)
  drivers    -> Why did it happen?      (which segment explains the change)
  anomalies  -> Anything strange?       (robust z-score, weekday-adjusted)
  trend      -> Which way is it going?  (linear regression on monthly totals)
  top_bottom -> Who matters most?       (ranking + concentration)
  forecast   -> What's next?            (exponential smoothing)
  compare    -> How do segments compare? (per-segment change)
  target     -> Are we on track?        (actual vs target from another source)

Every finding gets  score = impact x confidence x novelty  and the best ones win.
"""
from __future__ import annotations

import warnings
from dataclasses import asdict, dataclass, field
from datetime import date

import numpy as np
import pandas as pd
from scipy import stats

from . import forecasting as F
from .formatting import fmt, fmt_delta, label, pct, pick
from .question_engine import Plan
from .semantic import Dataset, Metric
from .store import Store


@dataclass
class Insight:
    type: str
    score: float
    headline: str
    evidence: dict = field(default_factory=dict)
    chart: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Context:
    plan: Plan
    ds: Dataset
    metric: Metric
    store: Store
    history: pd.DataFrame          # all rows up to period end (with filters)
    cur: pd.DataFrame
    prev: pd.DataFrame
    full: pd.DataFrame             # all rows, all dates (with filters)
    _cache: dict = field(default_factory=dict, repr=False)

    @property
    def recent(self) -> pd.DataFrame:
        """Rows to use for trend / anomaly / forecast: the asked period, or the latest data if none was named."""
        return self.history if self.plan.period and self.plan.period.explicit else self.full

    @property
    def scope(self) -> str:
        if not self.plan.filters:
            return ""
        parts = [", ".join(v) for v in self.plan.filters.values()]
        return " in " + " / ".join(parts)


# ---------------------------------------------------------------- helpers
@dataclass
class Cleaned:
    raw_daily: pd.Series
    daily: pd.Series               # one-off days replaced by a typical day
    outliers: list                 # list[F.Outlier]
    monthly: pd.Series             # monthly totals built from the cleaned days
    monthly_raw: pd.Series
    adjusted_months: list[str]


def _cleaned(c: Context) -> Cleaned:
    """Cleaned version of the full history (computed once per question)."""
    if "clean" in c._cache:
        return c._cache["clean"]
    m, data = c.metric, c.full
    raw = F.daily_series(data, m)
    if m.additive:
        daily, outs = F.clean_daily(raw)
        monthly = F.monthly_from_daily(daily, m)
        adj = []
    else:
        daily, outs = raw, []
        monthly, adj = F.hampel_monthly(_monthly(data, m).dropna())
    res = Cleaned(raw, daily, outs, monthly, _monthly(data, m), adj)
    c._cache["clean"] = res
    return res


def _outliers_in(cl: Cleaned, start, end) -> list:
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    return [o for o in cl.outliers if s <= o.date <= e]


def _spike_note(outs: list, m: Metric, ds: Dataset) -> str:
    if not outs:
        return ""
    o = outs[0]
    more = f" and {len(outs) - 1} other one-off day{'s' if len(outs) > 2 else ''}" if len(outs) > 1 else ""
    return f"one-off day on {o.date.strftime('%d %b %Y')} ({fmt_delta(o.excess, m, ds)} above a normal day){more}"

def _value(df: pd.DataFrame, m: Metric) -> float:
    return m.aggregate(df[m.column]) if len(df) else 0.0


def _by(df: pd.DataFrame, m: Metric, col: str) -> pd.Series:
    if not len(df):
        return pd.Series(dtype=float)
    return df.groupby(col)[m.column].agg(m.agg).astype(float)


def _monthly(df: pd.DataFrame, m: Metric) -> pd.Series:
    if not len(df):
        return pd.Series(dtype=float)
    s = df.groupby(df["_date"].dt.to_period("M"))[m.column].agg(m.agg).astype(float)
    full = pd.period_range(s.index.min(), s.index.max(), freq="M")
    return s.reindex(full, fill_value=0.0 if m.additive else np.nan)


def _complete_months(s: pd.Series, last_day: date) -> pd.Series:
    """Drop the last month if the data stops part-way through it."""
    if len(s) and pd.Timestamp(last_day) < s.index[-1].end_time.normalize():
        return s.iloc[:-1]
    return s


def _clip(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


# ---------------------------------------------------------------- detectors
def detect_change(c: Context) -> list[Insight]:
    p, m, ds = c.plan.period, c.metric, c.ds
    cur, prev = _value(c.cur, m), _value(c.prev, m)
    delta = cur - prev
    change = (delta / prev * 100) if prev else None
    name = label(m)
    if change is None:
        head = f"{name}{c.scope} was {fmt(cur, m, ds)} in {p.label}."
        return [Insight("change", 0.3, head, {"current": cur, "previous": prev}, None)]

    if abs(change) < 1:
        head = f"{name}{c.scope} was flat at {fmt(cur, m, ds)} in {p.label} ({fmt_delta(delta, m, ds)} vs {p.prev_label})."
    else:
        up = change > 0
        verb = pick(["rose", "grew", "increased"], c.plan.question) if up else pick(["fell", "dropped", "declined"], c.plan.question)
        head = f"{name}{c.scope} {verb} {pct(change)} to {fmt(cur, m, ds)} in {p.label} vs {p.prev_label} ({fmt_delta(delta, m, ds)})."
        # same move a year earlier? then it is probably seasonal
        if p.grain in ("month", "quarter") and "last year" not in p.prev_label and len(c.full):
            ly_s, ly_e = pd.Timestamp(p.start) - pd.DateOffset(years=1), pd.Timestamp(p.end) - pd.DateOffset(years=1)
            lyp_s, lyp_e = pd.Timestamp(p.prev_start) - pd.DateOffset(years=1), pd.Timestamp(p.prev_end) - pd.DateOffset(years=1)
            f = c.full
            ly = _value(f[(f["_date"] >= ly_s) & (f["_date"] <= ly_e)], m)
            lyp = _value(f[(f["_date"] >= lyp_s) & (f["_date"] <= lyp_e)], m)
            if ly and lyp:
                ly_change = (ly - lyp) / lyp * 100
                if abs(change) >= 5 and np.sign(ly_change) == np.sign(change) and abs(ly_change) >= 0.5 * abs(change):
                    head += f" The same thing happened a year ago ({'+' if ly_change >= 0 else '−'}{pct(ly_change)}), so this looks seasonal."
    extra: dict = {}
    score_change = change
    if ds.date_column and len(c.full):
        cl = _cleaned(c)
        # 1) a one-off day in either period can create (or hide) the whole change
        if m.additive:
            oc, op = _outliers_in(cl, p.start, p.end), _outliers_in(cl, p.prev_start, p.prev_end)
            if oc or op:
                adj_cur = cur - sum(o.excess for o in oc)
                adj_prev = prev - sum(o.excess for o in op)
                if adj_prev:
                    adj = (adj_cur - adj_prev) / adj_prev * 100
                    if abs(adj - change) >= 3:
                        where = "this period" if oc else "the comparison period"
                        head += (f" Excluding a {_spike_note(oc or op, m, ds)} in {where}, the underlying change is "
                                 f"{'+' if adj >= 0 else '−'}{pct(adj)}.")
                        extra["underlying_pct_change"] = adj
                        extra["excluded_days"] = [{"date": o.date.strftime("%d %b %Y"), "excess": o.excess}
                                                  for o in (oc + op)]
                        score_change = adj
        # 2) is the move bigger than the usual period-to-period swing?
        swing = _typical_swing(cl, p, m)
        if swing and "same period last year" not in p.prev_label:
            med, sd = swing
            extra["typical_swing_pct"] = {"median": med, "spread": sd}
            if abs(score_change - med) <= 1.5 * sd:
                head += (f" That is within the normal {p.grain}-to-{p.grain} range "
                         f"(typically {med:+.0f}% ± {sd:.0f}%).")
                score_change = score_change * 0.5
            elif abs(score_change - med) > 2.5 * sd:
                head += f" That is well outside the normal {p.grain}-to-{p.grain} range ({med:+.0f}% ± {sd:.0f}%)."
    impact = _clip(abs(score_change) / 20)
    conf = 0.9 if len(c.prev) > 30 else 0.6
    chart = {"type": "bar", "labels": [p.prev_label, p.label],
             "series": [{"name": name, "values": [round(prev, 2), round(cur, 2)]}],
             "highlight": [1], "format": m.format}
    return [Insight("change", max(0.25, impact * conf), head,
                    {"current": cur, "previous": prev, "delta": delta, "pct_change": change,
                     "period": p.label, "compare_to": p.prev_label, **extra}, chart)]


def _typical_swing(cl: Cleaned, p, m: Metric) -> tuple[float, float] | None:
    """Median and robust spread of past period-over-period % changes (spikes removed)."""
    if p.grain not in ("month", "quarter"):
        return None
    s = cl.monthly.dropna()
    s = s[s.index.end_time < pd.Timestamp(p.start)]       # only full periods before the one asked about
    if p.grain == "quarter":
        q = s.index.asfreq("Q")
        cnt = s.groupby(q).size()
        agg = s.groupby(q).agg("sum" if m.additive else "mean")
        s = agg[cnt == 3]
    ch = s.pct_change().replace([np.inf, -np.inf], np.nan).dropna() * 100
    if len(ch) < (5 if p.grain == "month" else 3):
        return None
    med = float(ch.median())
    sd = float(1.4826 * (ch - med).abs().median()) or float(ch.std())
    return (med, max(sd, 1.0)) if sd else None


def detect_drivers(c: Context) -> list[Insight]:
    m, ds = c.metric, c.ds
    if not m.additive or len(c.prev) + len(c.cur) < 60:
        return []  # too little data for a reliable 'why'
    total_delta = _value(c.cur, m) - _value(c.prev, m)
    base = abs(_value(c.prev, m)) or 1
    if abs(total_delta) / base < 0.01:
        return []
    total_pct = total_delta / base
    candidates = []
    for dim_name, dim in ds.dimensions.items():
        if len(c.plan.filters.get(dim_name, [])) == 1:
            continue  # already filtered to one value
        cur_s, prev_s = _by(c.cur, m, dim.column), _by(c.prev, m, dim.column)
        delta = cur_s.sub(prev_s, fill_value=0)
        if len(delta) < 2 or len(delta) > 100:
            continue
        # what each segment would have changed if everyone moved by the same %
        expected = prev_s.reindex(delta.index, fill_value=0) * total_pct
        excess = delta - expected
        unevenness = float(excess.abs().max()) / abs(total_delta)
        same_dir = delta[np.sign(delta) == np.sign(total_delta)]
        if same_dir.empty:
            continue
        top = (same_dir / total_delta).sort_values(ascending=False)
        seg_pct = (delta / prev_s.reindex(delta.index)).replace([np.inf, -np.inf], np.nan) * 100
        candidates.append((unevenness, dim_name, dim.column, delta, top, seg_pct))
    if not candidates:
        return []
    candidates.sort(key=lambda x: x[0], reverse=True)
    unevenness, dim_name, col, delta, top, seg_pct = candidates[0]
    leader, leader_share = top.index[0], float(top.iloc[0])
    direction = "drop" if total_delta < 0 else "increase"

    if unevenness < 0.25:
        # nobody stands out: every segment moved by about the same %
        d0 = min(candidates, key=lambda x: x[0])
        sp = d0[5].dropna()
        others = [x[1] + "s" for x in sorted(candidates, key=lambda x: x[0]) if x[1] != d0[1]][:3]
        head = (f"The {direction} is broad-based: no single segment explains it. Every {d0[1]} moved by a similar amount "
                f"({sp.min():+.0f}% to {sp.max():+.0f}%)" + (f", and the same holds for {' and '.join(others)}." if others else "."))
        chart_delta = d0[3]
        chart = {"type": "hbar", "labels": [str(i) for i in chart_delta.index],
                 "series": [{"name": f"Change in {label(m).lower()}", "values": [round(float(v), 2) for v in chart_delta.values]}],
                 "highlight": [], "format": m.format, "diverging": True, "title": f"Change by {d0[1]}"}
        return [Insight("drivers", 0.6, head, {"broad_based": True, "dimension": d0[1],
                                                "segment_pct_change": {str(k): float(v) for k, v in sp.items()},
                                                "total_delta": total_delta}, chart)]

    if leader_share > 1.05:
        head = (f"{dim_name.capitalize()} {leader} alone added {fmt_delta(delta[leader], m, ds)} — more than the whole "
                f"{direction} of {fmt(abs(total_delta), m, ds)}, so other {dim_name}s moved the other way.")
    else:
        head = pick([
            f"Mainly driven by {dim_name} {leader}: {fmt_delta(delta[leader], m, ds)}, {leader_share:.0%} of the {direction}.",
            f"{dim_name.capitalize()} {leader} explains most of the {direction}: {fmt_delta(delta[leader], m, ds)} ({leader_share:.0%} of the change).",
        ], c.plan.question)
        if len(top) > 1 and top.iloc[1] > 0.15:
            head += f" Next: {top.index[1]} ({fmt_delta(delta[top.index[1]], m, ds)})."
    # the biggest segment moving against the total (often the real story)
    against = []
    for _, dn, _, dl, _, _ in candidates:
        opp = dl[np.sign(dl) == -np.sign(total_delta)]
        if len(opp):
            k = opp.abs().idxmax()
            against.append((abs(float(opp[k])), dn, k, float(opp[k])))
    if against:
        size, dn, k, v = max(against)
        if size / abs(total_delta) > 0.3:
            head += f" Pulling the other way: {dn} {k} ({fmt_delta(v, m, ds)})."

    ordered = delta.reindex(delta.abs().sort_values(ascending=False).index).head(8)
    chart = {"type": "hbar", "labels": [str(i) for i in ordered.index],
             "series": [{"name": f"Change in {label(m).lower()}", "values": [round(float(v), 2) for v in ordered.values]}],
             "highlight": [0], "format": m.format, "diverging": True,
             "title": f"Change by {dim_name}"}
    other = [{"dimension": d, "top_segment": str(t.index[0]), "share": float(t.iloc[0])} for _, d, _, _, t, _ in candidates[1:4]]
    return [Insight("drivers", _clip(0.4 + 0.6 * min(leader_share, 1)) * 0.95, head,
                    {"dimension": dim_name, "segment": str(leader), "segment_delta": float(delta[leader]),
                     "share_of_change": leader_share, "total_delta": total_delta, "other_dimensions": other}, chart)]


def detect_anomalies(c: Context, z_cut: float = 3.5) -> list[Insight]:
    m, ds, p = c.metric, c.ds, c.plan.period
    if not len(c.history):
        return []
    data = c.recent
    end = data["_date"].max()
    start = min(pd.Timestamp(p.start), end - pd.Timedelta(days=89)) if p.explicit else end - pd.Timedelta(days=89)
    win = data[data["_date"] >= start]
    daily = win.groupby(win["_date"].dt.normalize())[m.column].agg(m.agg).astype(float)
    if len(daily) < 21:
        return []
    daily = daily.reindex(pd.date_range(daily.index.min(), daily.index.max(), freq="D"),
                          fill_value=0.0 if m.additive else np.nan).dropna()
    # weekday adjustment so normal weekends are not flagged
    wd_med = daily.groupby(daily.index.weekday).transform("median").replace(0, np.nan)
    ratio = (daily / wd_med).fillna(1.0)
    med = ratio.median()
    mad = (ratio - med).abs().median()
    if mad == 0:
        return []
    z = 0.6745 * (ratio - med) / mad
    flagged = z[z.abs() > z_cut].sort_values(key=lambda s: s.abs(), ascending=False)
    if flagged.empty:
        return []
    top = flagged.head(3)
    items = []
    for d, zv in top.items():
        typical = float(wd_med.loc[d])
        items.append({"date": d.strftime("%d %b %Y"), "value": float(daily.loc[d]), "typical": typical,
                      "z": float(zv), "direction": "high" if zv > 0 else "low"})
    first = items[0]
    times = first["value"] / first["typical"] if first["typical"] else None
    times_txt = f", about {times:.1f}× normal" if times and times >= 1.5 else ""
    head = (f"Unusual day: {first['date']} — {label(m).lower()}{c.scope} was unusually {first['direction']} at "
            f"{fmt(first['value'], m, ds)} (typical ≈ {fmt(first['typical'], m, ds)}{times_txt}).")
    if len(items) > 1:
        head += f" {len(flagged) - 1} other unusual day{'s' if len(flagged) > 2 else ''} in the last {len(daily)} days."

    # bring in the driver of the spike: which segment made the day unusual
    day_rows = win[win["_date"].dt.normalize() == pd.Timestamp(first["date"])]
    if len(day_rows) and m.additive:
        best = None
        for dim_name, dim in ds.dimensions.items():
            s = _by(day_rows, m, dim.column)
            if len(s) > 1 and s.max() / s.sum() > 0.5:
                share = s.max() / s.sum()
                if not best or share > best[2]:
                    best = (dim_name, s.idxmax(), share)
        if best:
            head += f" {best[2]:.0%} of it came from {best[0]} = {best[1]}."
            first["main_segment"] = {"dimension": best[0], "value": str(best[1]), "share": float(best[2])}

    hl = [int(daily.index.get_loc(pd.Timestamp(i["date"]))) for i in items]
    chart = {"type": "line", "labels": [d.strftime("%d %b") for d in daily.index],
             "series": [{"name": f"Daily {label(m).lower()}", "values": [round(float(v), 2) for v in daily.values]}],
             "highlight": hl, "format": m.format, "title": "Daily values (red = unusual)"}
    impact = _clip(abs(first["z"]) / 15)
    return [Insight("anomaly", _clip(0.35 + 0.6 * impact), head, {"anomalies": items, "window_days": len(daily)}, chart)]


def detect_trend(c: Context) -> list[Insight]:
    """Robust trend: spikes removed, Theil-Sen slope, Mann-Kendall test, seasonality-aware, YoY."""
    m, ds, p = c.metric, c.ds, c.plan.period
    data = c.recent
    if not len(data):
        return []
    cl = _cleaned(c)
    last_day = data["_date"].max().date()
    full_s = _complete_months(cl.monthly, last_day).dropna()
    full_s = full_s[full_s.index <= pd.Period(last_day, "M")]
    if c.plan.intent == "trend" and p.explicit and p.grain in ("year", "month") and (p.end - p.start).days > 90:
        s = full_s[full_s.index >= pd.Period(p.start, "M")]
    else:
        s = full_s.tail(12)
    if len(s) < 4:
        return []
    seas = F.seasonal_strength(full_s.values)
    # call it 'seasonal' only if the pattern repeats AND the yearly swing is big enough to matter
    strong_season = seas > 0.5 and F.seasonal_amplitude(full_s.values) > 0.1
    tr = F.robust_trend(s.values, seasonal_hint=seas if (strong_season and len(s) >= F.SEASON + 4) else 0.0)
    yoy = F.robust_trend(full_s.values, seasonal_hint=seas).yoy_pct if len(full_s) >= F.SEASON + 3 else None
    rate, n = tr.pct_per_month, len(s)
    name = label(m)
    steady = tr.p_value < 0.05 and abs(rate) >= 0.3
    leaning = not steady and tr.p_value < 0.2 and abs(rate) >= 0.5
    if strong_season and n >= 12 and not tr.deseasonalised and not steady:
        head = (f"{name}{c.scope} follows a strong yearly pattern rather than a straight-line trend "
                f"over the last {n} months.")
        score = 0.45
    elif steady:
        word = "upward" if rate > 0 else "downward"
        head = pick([
            f"{name}{c.scope} is on a steady {word} trend: about {fmt_delta(tr.slope, m, ds)} ({rate:+.1f}%) per month over the last {n} months.",
            f"Over the last {n} months, {name.lower()}{c.scope} has been trending {'up' if rate > 0 else 'down'} by roughly {abs(rate):.1f}% a month.",
        ], c.plan.question)
        if tr.deseasonalised:
            head += " (seasonal ups and downs removed)."
        score = _clip(0.3 + abs(rate) / 6) * (0.95 if tr.r_squared > 0.5 else 0.75)
    elif leaning:
        head = (f"{name}{c.scope} leans {'up' if rate > 0 else 'down'} ({rate:+.1f}% a month over the last {n} months), "
                f"but not steadily enough to call it a clear trend.")
        score = 0.35
    else:
        head = f"No clear trend in {name.lower()}{c.scope} over the last {n} months — it moves up and down without a steady direction."
        score = 0.25
    # momentum: are the latest months breaking away from the trend line?
    momentum = None
    if n >= 6 and (steady or leaning):
        recent_gap = float(s.values[-3:].sum() / tr.fitted[-3:].sum() - 1) * 100 if tr.fitted[-3:].sum() else 0.0
        resid = (s.values - tr.fitted) / np.where(tr.fitted == 0, 1, tr.fitted)
        noise = float(np.std(resid[:-3])) * 100 if n > 6 else float(np.std(resid)) * 100
        if abs(recent_gap) > max(4.0, 1.5 * noise):
            momentum = recent_gap
            head += (f" But the last 3 months are running {pct(recent_gap)} "
                     f"{'above' if recent_gap > 0 else 'below'} that trend — momentum has "
                     f"{'picked up' if recent_gap > 0 else 'slowed'}.")
    if yoy is not None:
        head += f" Versus the same months a year earlier: {'+' if yoy >= 0 else '−'}{pct(yoy)}."
    raw = _complete_months(_monthly(data, m), last_day).dropna()
    raw = raw[raw.index.isin(s.index)]
    best = raw.idxmax() if len(raw) else s.idxmax()
    worst = s.idxmin()
    spike_best = [o for o in cl.outliers if o.date.to_period("M") == best]
    head += f" Best month: {best.strftime('%b %Y')} ({fmt(raw.max() if len(raw) else s.max(), m, ds)}"
    head += ", boosted by a one-off day)." if spike_best else ")."
    if cl.outliers and any(o.date.to_period("M") in s.index for o in cl.outliers):
        head += " One-off days are left out of the trend line."
    chart = {"type": "line", "labels": [i.strftime("%b %Y") for i in s.index],
             "series": [{"name": name, "values": [round(float(v), 2) for v in (raw.reindex(s.index).fillna(s).values)]},
                        {"name": "Trend line", "values": [round(float(v), 2) for v in tr.fitted], "dashed": True}],
             "format": m.format, "title": "Monthly values"}
    return [Insight("trend", score, head, {
        "pct_per_month": rate, "p_value": tr.p_value, "r_squared": tr.r_squared, "months": n,
        "method": "Theil-Sen slope on log values + Mann-Kendall test" + (", deseasonalised" if tr.deseasonalised else ""),
        "seasonal_strength": seas, "strong_seasonality": strong_season, "yoy_pct": yoy, "recent_vs_trend_pct": momentum,
        "best_month": best.strftime("%b %Y"), "worst_month": worst.strftime("%b %Y"),
        "excluded_days": [o.date.strftime("%d %b %Y") for o in cl.outliers]}, chart)]


def detect_top_bottom(c: Context) -> list[Insight]:
    m, ds, plan = c.metric, c.ds, c.plan
    dims = [plan.group_by] if plan.group_by else [d for d in ds.dimensions if len(plan.filters.get(d, [])) != 1]
    out = []
    for dim_name in dims:
        if not dim_name:
            continue
        col = ds.dimensions[dim_name].column
        s = _by(c.cur, m, col).sort_values(ascending=plan.ascending)
        if len(s) < 2:
            continue
        n = min(plan.top_n, len(s))
        top = s.head(n)
        total = float(s.sum()) if m.additive else None
        word = "Bottom" if plan.ascending else "Top"
        if n == 1 or plan.intent != "top_n":
            lead = top.index[0]
            big = ("Lowest" if plan.ascending else "Highest") if not m.additive else ("Smallest" if plan.ascending else "Biggest")
            head = f"{big} {dim_name}{c.scope} in {plan.period.label if plan.period else 'the data'}: {lead} with {fmt(top.iloc[0], m, ds)}"
        else:
            listed = ", ".join(f"{k} ({fmt(v, m, ds)})" for k, v in top.items())
            head = f"{word} {n} {dim_name}s by {label(m).lower()}{c.scope}{' in ' + plan.period.label if plan.period else ''}: {listed}"
        share_txt = ""
        top3_share = None
        if total:
            lead_share = float(top.iloc[0]) / total
            share_txt = f" — {lead_share:.0%} of the total" if not plan.ascending else ""
            if len(s) >= 8 and not plan.ascending and len(c.cur) >= 50:
                top3_share = float(s.sort_values(ascending=False).head(3).sum()) / total
        head += share_txt + "."
        if top3_share and top3_share > 0.3:
            head += f" The top 3 {dim_name}s bring {top3_share:.0%} of {label(m).lower()} — a concentration risk."
        # change of each in the list vs previous period
        prev_s = _by(c.prev, m, col)
        movers = {}
        for k in top.index:
            pv = prev_s.get(k)
            if pv:
                movers[str(k)] = (float(top[k]) - float(pv)) / float(pv) * 100
        shown = s.head(min(max(n, 6), 12))
        chart = {"type": "hbar", "labels": [str(i) for i in shown.index],
                 "series": [{"name": label(m), "values": [round(float(v), 2) for v in shown.values]}],
                 "highlight": list(range(n if plan.intent == "top_n" else 1)), "format": m.format,
                 "title": f"{label(m)} by {dim_name}"}
        score = 0.35
        if plan.intent == "top_n":
            score = 0.9
        elif top3_share and top3_share > 0.3:
            score = 0.5 + 0.4 * top3_share
        out.append(Insight("top_bottom", score, head, {
            "dimension": dim_name, "ranking": [{"name": str(k), "value": float(v)} for k, v in top.items()],
            "top3_share": top3_share, "change_vs_previous_pct": movers}, chart))
    out.sort(key=lambda i: i.score, reverse=True)
    return out[:1] if plan.intent != "top_n" else out[:1]


def detect_forecast(c: Context, horizon: int = 3) -> list[Insight]:
    """Backtested forecast: several models compete on recent history; the most accurate (or a blend) wins."""
    m, ds = c.metric, c.ds
    data = c.full
    if not len(data):
        return []
    cl = _cleaned(c)
    last_day = data["_date"].max().date()
    s = _complete_months(cl.monthly, last_day).dropna()
    s = s[s.index <= pd.Period(last_day, "M")]
    if len(s) < 6:
        return []
    m_h = horizon
    import re as _re
    hit = _re.search(r"next\s+(\d{1,2})\s+month", c.plan.question.lower())
    if hit:
        m_h = max(1, min(12, int(hit.group(1))))
    nonneg = bool((s.values >= 0).all())
    nc = F.nowcast_month(cl.daily, cl.raw_daily, m)
    steps = m_h + (1 if nc else 0)            # a month in progress is the first step
    res = F.forecast(s.values, steps, nonneg=nonneg)
    fc, lo, hi = res.values.copy(), res.low.copy(), res.high.copy()
    seasonal_pattern = res.seasonal > 0.5 and F.seasonal_amplitude(s.values) > 0.1
    future = pd.period_range(s.index[-1] + 1, periods=steps, freq="M")
    if nc:
        # blend the run-rate projection with the model, trusting run-rate more as the month fills up
        w = nc.days_done / nc.days_total
        fc[0] = w * nc.projected + (1 - w) * max(fc[0], nc.booked)
        lo[0] = max(nc.booked, w * nc.low + (1 - w) * lo[0])
        hi[0] = w * nc.high + (1 - w) * hi[0]
    name = label(m)
    head = ""
    if nc:
        head = (f"{future[0].strftime('%B %Y')} is on pace for about {fmt(fc[0], m, ds)} "
                f"({fmt(nc.booked, m, ds)} booked in the first {nc.days_done} of {nc.days_total} days). ")
        fut, f_v, f_lo, f_hi = future[1:], fc[1:], lo[1:], hi[1:]
    else:
        fut, f_v, f_lo, f_hi = future, fc, lo, hi
    first = fut[0].strftime("%b %Y")
    head += (f"Forecast: {name.lower()}{c.scope} for {first} is likely around {fmt(f_v[0], m, ds)} "
             f"(80% range {fmt(max(f_lo[0], 0) if nonneg else f_lo[0], m, ds)}–{fmt(f_hi[0], m, ds)}).")
    total = float(np.sum(f_v))
    comp_txt, change = "", None
    if m_h > 1 and m.additive:
        ly = [p - 12 for p in fut]
        if seasonal_pattern and all(p in s.index for p in ly):
            base, comp_txt = float(s.loc[ly].sum()), f"the same {m_h} months last year"
        else:
            base, comp_txt = float(s.tail(m_h).sum()), f"the last {m_h} months"
        change = (total - base) / base * 100 if base else 0.0
        head += f" Next {m_h} months total ≈ {fmt(total, m, ds)}, {'+' if change >= 0 else '−'}{pct(change)} vs {comp_txt}."
    if res.wape is not None:
        head += (f" Tested on the last {res.backtests} months, this method ({res.method}) was off by "
                 f"{res.wape * 100:.1f}% on average — {res.accuracy_label} accuracy.")
    excl = [o for o in cl.outliers if o.date.to_period("M") in s.index]
    if excl:
        head += f" The {_spike_note(excl, m, ds)} is left out of the model."
    if seasonal_pattern and res.method_key.startswith(("snaive", "hw")) or (
            seasonal_pattern and "same month last year" in res.method):
        head += " A yearly seasonal pattern is built in."

    hist_raw = _complete_months(_monthly(data, m), last_day).dropna().tail(12)
    labels_ = [i.strftime("%b %Y") for i in hist_raw.index] + [f.strftime("%b %Y") for f in future]
    k = len(hist_raw)
    actual = [round(float(v), 2) for v in hist_raw.values] + [None] * steps
    if nc:
        actual[k] = round(nc.booked, 2)   # booked so far, shown as the last actual point
    join = round(float(s.values[-1]), 2)
    pred = [None] * (k - 1) + [join] + [round(float(v), 2) for v in fc]
    low_s = [None] * (k - 1) + [join] + [round(float(max(v, 0) if nonneg else v), 2) for v in lo]
    high_s = [None] * (k - 1) + [join] + [round(float(v), 2) for v in hi]
    chart = {"type": "line", "labels": labels_,
             "series": [{"name": "Actual", "values": actual},
                        {"name": "Forecast", "values": pred, "dashed": True},
                        {"name": "Likely low (80%)", "values": low_s, "band": True},
                        {"name": "Likely high (80%)", "values": high_s, "band": True, "fill": "-1"}],
             "format": m.format, "title": "Actual and forecast (shaded = 80% likely range)"}
    score = 0.9 if c.plan.intent == "forecast" else (0.3 if res.wape is None or res.wape > 0.15 else 0.4)
    return [Insight("forecast", score, head, {
        "method": res.method, "method_key": res.method_key,
        "months": [f.strftime("%b %Y") for f in fut],
        "forecast": [float(v) for v in f_v], "low": [float(v) for v in f_lo], "high": [float(v) for v in f_hi],
        "interval": "80%", "backtest_wape_pct": None if res.wape is None else res.wape * 100,
        "backtest_bias_pct": None if res.bias is None else res.bias * 100,
        "backtest_months": res.backtests, "accuracy": res.accuracy_label,
        "models_compared": res.leaderboard, "seasonal_strength": res.seasonal,
        "total_next_months": total if m.additive else None, "change_vs": comp_txt or None, "pct_change": change,
        "excluded_days": [{"date": o.date.strftime("%d %b %Y"), "excess": o.excess} for o in excl],
        "nowcast": None if not nc else {"month": nc.month.strftime("%b %Y"), "booked": nc.booked,
                                        "projected": float(fc[0]), "low": float(lo[0]), "high": float(hi[0]),
                                        "days_done": nc.days_done, "days_total": nc.days_total}}, chart)]


def detect_compare(c: Context) -> list[Insight]:
    m, ds, plan = c.metric, c.ds, c.plan
    dim_name = plan.group_by
    if not dim_name:
        return []
    col = ds.dimensions[dim_name].column
    cur_s, prev_s = _by(c.cur, m, col), _by(c.prev, m, col)
    keys = plan.filters.get(dim_name) or list(cur_s.sort_values(ascending=False).index[:8])
    rows = []
    for k in keys:
        cv, pv = float(cur_s.get(k, 0)), float(prev_s.get(k, 0))
        rows.append((str(k), pv, cv, (cv - pv) / pv * 100 if pv else None))
    rows = [r for r in rows if r[3] is not None]
    if len(rows) < 2:
        return []
    best = max(rows, key=lambda r: r[3])
    worst = min(rows, key=lambda r: r[3])
    p = plan.period
    head = (f"Comparing {dim_name}s ({p.label} vs {p.prev_label}): {best[0]} did best "
            f"({'+' if best[3] >= 0 else '−'}{pct(best[3])}), {worst[0]} did worst ({'+' if worst[3] >= 0 else '−'}{pct(worst[3])}).")
    gap = best[3] - worst[3]
    chart = {"type": "groupbar", "labels": [r[0] for r in rows],
             "series": [{"name": p.prev_label, "values": [round(r[1], 2) for r in rows]},
                        {"name": p.label, "values": [round(r[2], 2) for r in rows]}],
             "format": m.format, "title": f"{label(m)} by {dim_name}"}
    return [Insight("compare", _clip(0.6 + gap / 100), head, {
        "rows": [{"segment": r[0], "previous": r[1], "current": r[2], "pct_change": r[3]} for r in rows]}, chart)]


def detect_target(c: Context) -> list[Insight]:
    ds, m, p = c.ds, c.metric, c.plan.period
    t = ds.targets
    if not t or m.name != t.get("metric") or not c.store.has_table(t["table"]):
        return []
    if any(d != t.get("join_dimension") for d in c.plan.filters):
        return []  # targets only exist at the join-dimension level
    targets = c.store.table(t["table"])
    jd = t.get("join_dimension")
    months = pd.period_range(pd.Period(p.start, "M"), pd.Period(p.end, "M"), freq="M").astype(str)
    tg = targets[targets[t["month_column"]].astype(str).isin(months)]
    if jd and c.plan.filters.get(jd):
        tg = tg[tg[ds.dimensions[jd].column].isin(c.plan.filters[jd])]
    if tg.empty:
        return []
    # pro-rate each month's target by the share of that month's normal business already covered
    # (weekday-weighted: quiet weekends count for less than busy weekdays)
    cl = _cleaned(c)
    shares = {}
    for mo in months:
        per = pd.Period(mo)
        ms, me = per.start_time.date(), per.end_time.date()
        cs, ce = max(ms, p.start), min(me, p.end)
        if ce < cs:
            shares[mo] = 0.0
        elif cs == ms and ce == me:
            shares[mo] = 1.0
        else:
            within = F.weekday_weighted_share(cl.daily, ms, me, ce)
            before = F.weekday_weighted_share(cl.daily, ms, me, cs - pd.Timedelta(days=1).to_pytimedelta()) if cs > ms else 0.0
            shares[mo] = max(0.0, within - before)
    mcol = t["month_column"]
    tg = tg.assign(_share=tg[mcol].astype(str).map(shares).fillna(0.0))
    tg = tg.assign(_t=tg[t["target_column"]] * tg["_share"])
    target = float(tg["_t"].sum())
    full_target = float(tg[t["target_column"]].sum())
    actual = _value(c.cur, m)
    gap = (actual - target) / target * 100 if target else 0
    status = "ahead of" if gap >= 0 else "behind"
    head = f"{label(m)}{c.scope} is {status} target in {p.label}: {fmt(actual, m, ds)} vs {fmt(target, m, ds)} ({'+' if gap >= 0 else '−'}{pct(gap)})."
    if target and full_target and target < full_target * 0.999:
        head += " (Target pro-rated by weekday pattern for the days covered.)"
    spikes = _outliers_in(cl, p.start, p.end) if m.additive else []
    underlying_gap = None
    if spikes and target:
        adj = actual - sum(o.excess for o in spikes)
        underlying_gap = (adj - target) / target * 100
        if (underlying_gap >= 0) != (gap >= 0) or abs(underlying_gap - gap) >= 3:
            head += (f" Without the {_spike_note(spikes, m, ds)}, it would be "
                     f"{'+' if underlying_gap >= 0 else '−'}{pct(underlying_gap)} vs target.")
    # month in progress: where will we land?
    projection = None
    nc = F.nowcast_month(cl.daily, cl.raw_daily, m)
    if nc and p.end == cl.raw_daily.index.max().date() and str(nc.month) in months:
        rest = nc.projected - nc.booked
        landing = actual + rest
        lgap = (landing - full_target) / full_target * 100 if full_target else 0.0
        projection = {"projected": landing, "full_target": full_target, "gap_pct": lgap,
                      "low": actual + (nc.low - nc.booked), "high": actual + (nc.high - nc.booked)}
        head += (f" On the current pace it lands at about {fmt(landing, m, ds)} vs the full target of "
                 f"{fmt(full_target, m, ds)} ({'+' if lgap >= 0 else '−'}{pct(lgap)})")
        need = full_target - actual
        days_left = nc.days_total - nc.days_done
        if need > 0 and days_left > 0:
            typical_rest = rest / days_left
            head += (f"; hitting it needs {fmt(need / days_left, m, ds)} a day for the last {days_left} days "
                     f"vs a typical {fmt(typical_rest, m, ds)}.")
        else:
            head += "."
    chart = None
    if jd and jd in ds.dimensions:
        col = ds.dimensions[jd].column
        act = _by(c.cur, m, col)
        tgt = tg.groupby(col)["_t"].sum()
        both = pd.DataFrame({"actual": act, "target": tgt}).dropna()
        if len(both) > 1:
            both["gap"] = (both["actual"] - both["target"]) / both["target"] * 100
            w = both["gap"].idxmin()
            if both.loc[w, "gap"] < 0:
                head += f" Biggest gap: {w} ({'−'}{pct(both.loc[w, 'gap'])} vs target)."
            chart = {"type": "groupbar", "labels": [str(i) for i in both.index],
                     "series": [{"name": "Target", "values": [round(float(v), 2) for v in both["target"]]},
                                {"name": "Actual", "values": [round(float(v), 2) for v in both["actual"]]}],
                     "format": m.format, "title": f"Actual vs target by {jd}"}
    score = 0.9 if c.plan.intent == "target" else _clip(abs(gap) / 15) * 0.8
    return [Insight("target", score, head, {"actual": actual, "target": target, "gap_pct": gap,
                                            "full_period_target": full_target, "projection": projection,
                                            "underlying_gap_pct": underlying_gap}, chart)]


DETECTORS = {
    "change": detect_change, "drivers": detect_drivers, "anomaly": detect_anomalies,
    "trend": detect_trend, "top_bottom": detect_top_bottom, "forecast": detect_forecast,
    "compare": detect_compare, "target": detect_target,
}

# which checks to run for each kind of question (first = main answer)
INTENT_DETECTORS = {
    "total": ["change", "drivers", "top_bottom"],
    "why": ["drivers", "change", "anomaly"],
    "trend": ["trend", "anomaly", "forecast"],
    "top_n": ["top_bottom", "change"],
    "anomaly": ["anomaly", "change"],
    "forecast": ["forecast", "trend"],
    "compare": ["compare", "change", "drivers"],
    "target": ["target", "change", "drivers"],
    "overview": ["change", "drivers", "anomaly", "trend", "top_bottom", "target", "forecast"],
}


class InsightEngine:
    def __init__(self, store: Store) -> None:
        self.store = store

    def run(self, plan: Plan, max_insights: int = 4) -> list[Insight]:
        ds = self.store.datasets[plan.dataset]
        m = ds.metrics[plan.metric]
        if ds.date_column and plan.period:
            history = self.store.rows(ds, None, plan.period.end, plan.filters)
            cur = history[(history["_date"].dt.date >= plan.period.start) & (history["_date"].dt.date <= plan.period.end)]
            prev = history[(history["_date"].dt.date >= plan.period.prev_start) & (history["_date"].dt.date <= plan.period.prev_end)]
            full = self.store.rows(ds, None, None, plan.filters)
        else:
            history = cur = full = self.store.rows(ds, filters=plan.filters)
            prev = cur.iloc[0:0]
        ctx = Context(plan, ds, m, self.store, history, cur, prev, full)

        names = INTENT_DETECTORS.get(plan.intent, INTENT_DETECTORS["overview"])
        if not ds.date_column:
            names = ["top_bottom"]
        found: list[Insight] = []
        for i, name in enumerate(names):
            try:
                res = DETECTORS[name](ctx)
            except Exception as e:  # one failing check must not break the answer
                res = []
                plan.notes.append(f"{name} check skipped: {e}")
            for ins in res:
                if plan.intent != "overview" and i == 0:
                    ins.score = min(1.0, ins.score + 0.5)   # the main answer to the question leads
                found.append(ins)

        # novelty: an anomaly already inside the period's change is less new; keep one per type
        found.sort(key=lambda x: x.score, reverse=True)
        seen, ranked = set(), []
        for ins in found:
            if ins.type in seen:
                continue
            seen.add(ins.type)
            ranked.append(ins)
        if plan.intent == "overview":
            # 'change' gives the context for everything else, keep it first
            ranked.sort(key=lambda x: (x.type != "change", -x.score))
        else:
            # the direct answer to the question always comes first
            primary = {"anomaly": "anomaly"}.get(names[0], names[0])
            ranked.sort(key=lambda x: (x.type != primary, -x.score))
        return ranked[:max_insights]
