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
    impact = _clip(abs(change) / 20)
    conf = 0.9 if len(c.prev) > 30 else 0.6
    chart = {"type": "bar", "labels": [p.prev_label, p.label],
             "series": [{"name": name, "values": [round(prev, 2), round(cur, 2)]}],
             "highlight": [1], "format": m.format}
    return [Insight("change", max(0.25, impact * conf), head,
                    {"current": cur, "previous": prev, "delta": delta, "pct_change": change,
                     "period": p.label, "compare_to": p.prev_label}, chart)]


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
    m, ds, p = c.metric, c.ds, c.plan.period
    data = c.recent
    s = _complete_months(_monthly(data, m), data["_date"].max().date() if len(data) else p.end).dropna()
    months = 12
    if c.plan.intent == "trend" and p.explicit and p.grain in ("year", "month") and (p.end - p.start).days > 90:
        s = s[s.index >= pd.Period(p.start, "M")]
    else:
        s = s.tail(months)
    if len(s) < 4:
        return []
    x = np.arange(len(s))
    res = stats.linregress(x, s.values)
    mean = float(np.mean(s.values)) or 1
    rate = res.slope / mean * 100
    significant = res.pvalue < 0.05
    if not significant or abs(rate) < 0.3:
        head = f"No clear trend in {label(m).lower()}{c.scope} over the last {len(s)} months — it moves up and down without a steady direction."
        score = 0.25
    else:
        word = "upward" if rate > 0 else "downward"
        head = pick([
            f"{label(m)}{c.scope} is on a steady {word} trend: about {fmt_delta(rate / 100 * mean, m, ds)} ({rate:+.1f}%) per month over the last {len(s)} months.",
            f"Over the last {len(s)} months, {label(m).lower()}{c.scope} has been trending {'up' if rate > 0 else 'down'} by roughly {abs(rate):.1f}% a month.",
        ], c.plan.question)
        score = _clip(0.3 + abs(rate) / 6) * (0.95 if res.rvalue ** 2 > 0.5 else 0.7)
    best, worst = s.idxmax(), s.idxmin()
    head += f" Best month: {best.strftime('%b %Y')} ({fmt(s.max(), m, ds)})."
    fit = res.intercept + res.slope * x
    chart = {"type": "line", "labels": [i.strftime("%b %Y") for i in s.index],
             "series": [{"name": label(m), "values": [round(float(v), 2) for v in s.values]},
                        {"name": "Trend line", "values": [round(float(v), 2) for v in fit], "dashed": True}],
             "format": m.format, "title": "Monthly values"}
    return [Insight("trend", score, head, {"pct_per_month": rate, "p_value": float(res.pvalue),
                                           "r_squared": float(res.rvalue ** 2), "months": len(s),
                                           "best_month": best.strftime("%b %Y"), "worst_month": worst.strftime("%b %Y")}, chart)]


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
    m, ds = c.metric, c.ds
    data = c.full
    if not len(data):
        return []
    s = _complete_months(_monthly(data, m), data["_date"].max().date()).dropna()
    if len(s) < 6:
        return []
    m_h = horizon
    import re as _re
    hit = _re.search(r"next\s+(\d{1,2})\s+month", c.plan.question.lower())
    if hit:
        m_h = max(1, min(12, int(hit.group(1))))
    try:
        from statsmodels.tsa.holtwinters import ExponentialSmoothing
        seasonal = "add" if len(s) >= 24 else None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model = ExponentialSmoothing(s.values, trend="add", damped_trend=True, seasonal=seasonal,
                                         seasonal_periods=12 if seasonal else None).fit()
        fc = model.forecast(m_h)
        resid_sd = float(np.std(model.resid)) if len(model.resid) else 0.0
        method = "exponential smoothing" + (" with seasonality" if seasonal else "")
        # 15-23 months: not enough for a seasonal model, but if last year's shape repeats, reuse it
        if not seasonal and len(s) >= 15:
            v = s.values
            lag_corr = np.corrcoef(v[12:], v[:-12])[0, 1] if len(v) - 12 >= 3 else 0
            if lag_corr > 0.5:
                ratio = v[-3:].sum() / v[-15:-12].sum() if v[-15:-12].sum() else 1.0
                fc = np.array([v[-12 + h] * ratio for h in range(m_h)])
                resid_sd = float(np.std(v[12:] - v[:-12] * ratio))
                method = "same months last year x recent growth (seasonal pattern detected)"
    except Exception:
        x = np.arange(len(s))
        res = stats.linregress(x, s.values)
        fc = res.intercept + res.slope * np.arange(len(s), len(s) + m_h)
        resid_sd = float(np.std(s.values - (res.intercept + res.slope * x)))
        method = "linear trend"
    if m.additive and (s.values >= 0).all():
        fc = np.clip(np.asarray(fc, dtype=float), 0, None)
    future = pd.period_range(s.index[-1] + 1, periods=m_h, freq="M")
    lo = [float(v - 1.96 * resid_sd * np.sqrt(i + 1)) for i, v in enumerate(fc)]
    hi = [float(v + 1.96 * resid_sd * np.sqrt(i + 1)) for i, v in enumerate(fc)]
    total = float(np.sum(fc))
    last3 = float(s.tail(m_h).sum())
    change = (total - last3) / last3 * 100 if last3 else 0
    first = future[0].strftime("%b %Y")
    head = (f"Forecast: {label(m).lower()}{c.scope} for {first} is likely around {fmt(fc[0], m, ds)} "
            f"(range {fmt(max(lo[0], 0), m, ds)}–{fmt(hi[0], m, ds)}).")
    if m_h > 1 and m.additive:
        head += f" Next {m_h} months total ≈ {fmt(total, m, ds)}, {'+' if change >= 0 else '−'}{pct(change)} vs the last {m_h} months."
    hist_tail = s.tail(12)
    labels_ = [i.strftime("%b %Y") for i in hist_tail.index] + [f.strftime("%b %Y") for f in future]
    actual = [round(float(v), 2) for v in hist_tail.values] + [None] * m_h
    pred = [None] * (len(hist_tail) - 1) + [round(float(hist_tail.values[-1]), 2)] + [round(float(v), 2) for v in fc]
    chart = {"type": "line", "labels": labels_,
             "series": [{"name": "Actual", "values": actual}, {"name": "Forecast", "values": pred, "dashed": True}],
             "format": m.format, "title": "Actual and forecast"}
    score = 0.9 if c.plan.intent == "forecast" else 0.3
    return [Insight("forecast", score, head, {
        "method": method, "months": [f.strftime("%b %Y") for f in future],
        "forecast": [float(v) for v in fc], "low": lo, "high": hi}, chart)]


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
    # pro-rate the target for partial months
    days_in = sum(pd.Period(mo).days_in_month for mo in months)
    days_cov = (p.end - p.start).days + 1
    factor = min(1.0, days_cov / days_in)
    target = float(tg[t["target_column"]].sum()) * factor
    actual = _value(c.cur, m)
    gap = (actual - target) / target * 100 if target else 0
    status = "ahead of" if gap >= 0 else "behind"
    head = f"{label(m)}{c.scope} is {status} target in {p.label}: {fmt(actual, m, ds)} vs {fmt(target, m, ds)} ({'+' if gap >= 0 else '−'}{pct(gap)})."
    chart = None
    if jd and jd in ds.dimensions:
        col = ds.dimensions[jd].column
        act = _by(c.cur, m, col)
        tgt = tg.groupby(col)[t["target_column"]].sum() * factor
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
    return [Insight("target", score, head, {"actual": actual, "target": target, "gap_pct": gap}, chart)]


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
        return ranked[:max_insights]
