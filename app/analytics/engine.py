"""Executes a QueryPlan against a table and writes the insight narrative (template-based NLG)."""
from __future__ import annotations

import re
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest, RandomForestRegressor
from sklearn.linear_model import Ridge

from . import forecasting as FC
from .common import (GRAIN_NAME, POLARITY, plural_unit, trim_partial_first, Result, aggregate, apply_filters, auto_grain, b, df_to_table, fmt,
                     fmt_change, group_agg, is_pct_col, last_period_partial, measure_label, pct, period_label, polarity_of, pts_words, sentiment,
                     strip_marks, time_series, times_words, tone)

warnings.filterwarnings("ignore", category=RuntimeWarning)
MAX_CATS = 20


# ================================================================== chart builders
def bar_chart(title, labels, values, name, horizontal=None, pct_fmt=False, highlight=None):
    labels = [str(l) for l in labels]
    if horizontal is None:
        horizontal = len(labels) > 8 or max((len(l) for l in labels), default=0) > 12
    return {"type": "hbar" if horizontal else "bar", "title": title, "labels": labels,
            "series": [{"name": name, "data": [None if pd.isna(v) else float(v) for v in values]}],
            "format": "percent" if pct_fmt else "number", "highlight": highlight}


def line_chart(title, labels, series, pct_fmt=False, y_title=None):
    return {"type": "line", "title": title, "labels": [str(l) for l in labels], "series": series,
            "format": "percent" if pct_fmt else "number", "y_title": y_title}


def _clean(vals):
    return [None if (v is None or pd.isna(v)) else float(v) for v in vals]


# ================================================================== helpers
PERIOD_DIM = re.compile(r"^(.*) \((day|week|month|quarter|year)\)$")


def ensure_dims(df: pd.DataFrame, plan) -> pd.DataFrame:
    """Creates derived period columns such as 'order_date (month)' on demand."""
    for d in plan.dimensions:
        if d not in df.columns:
            m = PERIOD_DIM.match(d)
            if m and m.group(1) in df.columns:
                df = df.copy()
                df[d] = df[m.group(1)].dt.to_period({"day": "D", "week": "W", "month": "M", "quarter": "Q", "year": "Y"}[m.group(2)])
    return df


def _top_other(s: pd.Series, k: int, agg: str) -> pd.Series:
    if len(s) <= k:
        return s
    head = s.iloc[:k - 1]
    if agg in ("sum", "count"):
        return pd.concat([head, pd.Series({f"Other ({len(s) - k + 1})": s.iloc[k - 1:].sum()})])
    return s.iloc[:k]


def _ordered_dim(df, dim) -> bool:
    s = df[dim]
    return isinstance(s.dtype, pd.PeriodDtype) or pd.api.types.is_numeric_dtype(s) or bool(re.search(r"year|month|quarter|week|period|rank|level|tier", dim, re.I))


def breakdown_insights(s: pd.Series, dim: str, mlabel: str, agg: str, pct_fmt: bool) -> list[str]:
    out = []
    if s.empty:
        return out
    total = s.sum()
    lead, lead_v = s.index[0], s.iloc[0]
    additive = agg in ("sum", "count") and (s >= 0).all() and total > 0
    if additive:
        out.append(f"{b(lead)} leads {dim} with {b(fmt(lead_v, pct_fmt))}, which is {b(f'{lead_v / total:.0%}')} of the total.")
        if len(s) >= 5:
            k = max(1, int(np.searchsorted(np.cumsum(s.values) / total, 0.8) + 1))
            out.append(f"Concentration: {b(k)} of {len(s)} {dim} values make up 80% of {mlabel.lower()}"
                       + (" — highly concentrated." if k <= len(s) * 0.25 else "."))
    else:
        out.append(f"{b(lead)} has the highest {mlabel.lower()} at {b(fmt(lead_v, pct_fmt))}.")
    if len(s) >= 2:
        second, sv = s.index[1], s.iloc[1]
        gap = pct(lead_v, sv)
        if gap is not None:
            out.append(f"{lead} is {b(f'{gap:.0%}')} ahead of runner-up {b(second)} ({fmt(sv, pct_fmt)}).")
        last, lv = s.index[-1], s.iloc[-1]
        if len(s) >= 3:
            ratio = (lead_v / lv) if lv not in (0, None) and lv > 0 and lead_v > 0 else None
            out.append(f"Lowest is {b(last)} at {fmt(lv, pct_fmt)}" + (f" — the leader is {ratio:.1f}× bigger." if ratio and ratio >= 1.5 else "."))
    if (s < 0).any() and agg == "sum":
        neg = s[s < 0]
        out.append(f"⚠️ {len(neg)} {dim} value(s) are negative: " + ", ".join(f"{i} ({fmt(v, pct_fmt)})" for i, v in neg.head(4).items()) + ".")
    return out


def trend_stats(full: pd.Series, grain: str):
    """Robust trend on a series of complete periods: Theil-Sen slope + Mann-Kendall test, seasonal pattern
    removed first when it is strong. Returns (TrendResult, strong_season) or (None, False)."""
    full = full.dropna()
    if len(full) < 4:
        return None, False
    period = FC.SEASON.get(grain, 1)
    v = full.values.astype(float)
    strong = FC.seasonal_strength(v, period) > 0.5 and FC.seasonal_amplitude(v, period) > 0.1
    return FC.robust_trend(v, period, deseasonalise=strong and len(v) >= period + 4), strong


def trend_insights(s: pd.Series, grain: str, mlabel: str, pct_fmt: bool, partial: bool,
                   clean: pd.Series | None = None, outliers: list | None = None) -> list[str]:
    out = []
    full = s.iloc[:-1] if partial and len(s) > 3 else s
    full = full.dropna()
    cfull = clean.reindex(full.index) if clean is not None else full
    if len(full) < 2:
        return out
    gname = GRAIN_NAME[grain]
    first, last = full.iloc[0], full.iloc[-1]
    ch = pct(last, first)
    # rates move in percentage points ("up 0.6 percentage points"), amounts in % ("up 124.0% (about 2.2 times)")
    moved = pts_words(last - first) if pct_fmt else fmt_change(ch) + times_words(ch)
    out.append(f"{mlabel} moved from {b(fmt(first, pct_fmt))} ({period_label(full.index[0], grain)}) to "
               f"{b(fmt(last, pct_fmt))} ({period_label(full.index[-1], grain)}): {moved}.")
    pk, tr = full.idxmax(), full.idxmin()
    out.append(f"Peak {gname}: {b(period_label(pk, grain))} at {fmt(full.max(), pct_fmt)}; "
               f"lowest: {b(period_label(tr, grain))} at {fmt(full.min(), pct_fmt)}.")
    tr, strong = trend_stats(cfull, grain)
    if tr is not None:
        direction = "upward" if tr.slope > 0 else "downward"
        strength = "steady" if tr.p_value < 0.05 else ("moderate" if tr.p_value < 0.2 else "noisy, weak")
        out.append(f"Overall a {strength} {direction} trend: "
                   + (tone(f"{'up' if tr.slope > 0 else 'down'} about {abs(tr.slope) * 100:.2f} percentage points a {gname}", sentiment(tr.slope))
                      if pct_fmt else
                      tone(f"{'up' if tr.pct_per_period > 0 else 'down'} about {abs(tr.pct_per_period):.1%} a {gname}", sentiment(tr.pct_per_period)))
                   + (", after taking out the seasonal pattern" if tr.deseasonalised else "")
                   + (" (outlier-resistant slope; statistically significant)." if tr.p_value < 0.05
                      else " (outlier-resistant slope; not statistically significant — read it as a tendency)."))
    outs = [o for o in (outliers or []) if full.index[0] <= o.date]
    if outs:
        o = outs[0]
        out.append(f"A one-off day on {b(o.date.strftime('%d %b %Y'))} ({'+' if o.excess >= 0 else ''}{fmt(o.excess, pct_fmt)} vs a normal day) "
                   f"is left out of the trend and momentum figures.")
    if len(full) >= 6:
        k = 3
        recent, prev = cfull.iloc[-k:].mean(), cfull.iloc[-2 * k:-k].mean()
        m = pct(recent, prev)
        if m is not None:
            word = "accelerating" if m > 0.05 else ("slowing" if m < -0.05 else "flat")
            out.append(f"Momentum: the last {k} {gname}s average {fmt(recent, pct_fmt)}, "
                       f"{pts_words(recent - prev) if pct_fmt else fmt_change(m)} on the {k} before ({word}).")
    if grain == "M" and len(full) >= 24:
        by_m = full.groupby(full.index.month).mean()
        hi, lo = by_m.idxmax(), by_m.idxmin()
        lift = pct(by_m.max(), by_m.mean())
        if lift and lift > 0.1:
            out.append(f"Seasonality: {b(pd.Timestamp(2000, hi, 1).strftime('%B'))} is typically strongest "
                       f"({b(f'{lift:.0%}')} above an average month); {pd.Timestamp(2000, lo, 1).strftime('%B')} is weakest.")
    if len(full) >= 3:
        d = (full.diff() if pct_fmt else full.pct_change()).replace([np.inf, -np.inf], np.nan).dropna()
        if len(d):
            j = d.idxmax()
            if d.max() > (0.01 if pct_fmt else 0.15):
                out.append(f"Biggest jump: {b(period_label(j, grain))} "
                           f"({pts_words(d.max()) if pct_fmt else fmt_change(d.max())} on the previous {gname}).")
    if partial:
        out.append(f"Note: {period_label(s.index[-1], grain)} looks incomplete (data ends {s.index[-1].strftime('%d %b')}…), so it is excluded from the change figures.")
    return out


# ================================================================== intents
def run(plan, table, catalog) -> Result:
    fn = INTENT_FN.get(plan.intent, do_overview)
    # every change in the answer is coloured by whether it is good news for the measure asked about
    tok = POLARITY.set(polarity_of((plan.measures or [None])[0], table))
    try:
        return fn(plan, table, catalog)
    finally:
        POLARITY.reset(tok)


def _kpi_delta(ch) -> dict:
    """A KPI tile's change: plain text plus good/bad for its colour."""
    return {"delta": fmt_change(ch, mark=False), "delta_dir": sentiment(ch)}


def do_help(plan, table, catalog) -> Result:
    r = Result(headline="Hi! Ask me anything about your connected data.")
    r.insights = [
        "I understand questions like **totals**, **breakdowns** (X by Y), **top/bottom N**, **trends over time**, "
        "**comparisons** (A vs B, 2024 vs 2025), **distributions**, **drivers & correlations**, **anomalies** and **forecasts**.",
        "Ask about a whole Tableau workbook or dashboard: *“summarize the Superstore dashboard”*.",
        "Follow-ups work: after *“sales by region”*, try *“now by category”* or *“only for 2024”*.",
        "If I misread a question, use **Fix** under the answer. I retrain on your correction straight away.",
    ]
    return r


def do_list_tables(plan, table, catalog) -> Result:
    rows = [[t.group, t.name, t.kind, t.profile["rows"], len(t.df.columns), ", ".join(t.profile["measures"][:4])]
            for t in catalog.tables.values()]
    r = Result(headline=f"{len(rows)} tables from {len(catalog.sources)} connected source(s).")
    r.table = {"columns": ["Source / workbook", "Table / view", "Kind", "Rows", "Columns", "Measures"], "rows": rows}
    return r


def do_describe(plan, table, catalog) -> Result:
    prof = table.profile
    rows = []
    for c, i in prof["columns"].items():
        if i["role"] == "measure":
            detail = f"{fmt(i.get('min'))} → {fmt(i.get('max'))}"
        elif i["role"] == "date":
            detail = f"{i.get('min')} → {i.get('max')}"
        else:
            detail = ", ".join(i.get("top_values", [])[:5])
        rows.append([c, i["role"], i["dtype"], i["nunique"], f"{i['nulls'] / max(prof['rows'], 1):.1%}", detail])
    r = Result(headline=f"{b(table.name)} has {prof['rows']:,} rows and {len(rows)} columns.")
    r.insights = [f"Measures (numbers I can add up): {', '.join(prof['measures']) or 'none'}.",
                  f"Dimensions (categories to group by): {', '.join(prof['dimensions'][:12]) or 'none'}.",
                  f"Date columns: {', '.join(prof['dates']) or 'none'}."]
    nulls = [(c, i["nulls"]) for c, i in prof["columns"].items() if i["nulls"]]
    if nulls:
        worst = max(nulls, key=lambda t: t[1])
        r.insights.append(f"Data quality: {len(nulls)} column(s) have blanks; worst is {b(worst[0])} ({worst[1] / prof['rows']:.0%} empty).")
    r.table = {"columns": ["Column", "Role", "Type", "Unique", "Empty", "Range / top values"], "rows": rows}
    return r


def do_aggregate(plan, table, catalog) -> Result:
    prof = table.profile
    df, desc = apply_filters(table.df, plan, prof)
    r = Result(filters_applied=desc)
    if df.empty:
        r.headline = "No rows match those filters."
        return r
    measures = plan.measures[:4] or [None]
    for m in measures:
        agg = plan.agg if m else "count"
        if plan.agg == "nunique" and plan.dimensions:
            v, label = df[plan.dimensions[0]].nunique(), f"Distinct {plan.dimensions[0]}"
        else:
            v, label = aggregate(df, m, agg), measure_label(m, agg)
        pf = is_pct_col(m, df[m]) if m else False
        kpi = {"label": label, "value": fmt(v, pf)}
        # share of the unfiltered total
        if desc and agg in ("sum", "count"):
            whole = aggregate(table.df, m, agg)
            if whole:
                kpi["sub"] = f"{v / whole:.1%} of all data"
        r.kpis.append(kpi)
    m0 = measures[0]
    agg0 = plan.agg if m0 else "count"
    first = r.kpis[0]
    r.headline = f"{first['label']}{' for ' + '; '.join(desc) if desc else ''}: {b(first['value'])}."
    if "sub" in first:
        r.insights.append(f"That is {b(first['sub'])} — the rest comes from other segments/periods.")
    dc = plan.date_col
    if dc and agg0 in ("sum", "count", "mean") and df[dc].notna().sum() > 10:
        grain = auto_grain(df[dc])
        s = time_series(df, dc, m0, agg0, grain)
        partial = last_period_partial(df, dc, grain, s)
        full = s.iloc[:-1] if partial else s
        if len(full) >= 2 and grain != "D":
            ch = pct(full.iloc[-1], full.iloc[-2])
            r.insights.append(f"Latest full {GRAIN_NAME[grain]} ({period_label(full.index[-1], grain)}): "
                              f"{b(fmt(full.iloc[-1]))}, {fmt_change(ch)} vs the previous {GRAIN_NAME[grain]}.")
            r.kpis[0].update(_kpi_delta(ch))
        r.charts.append(line_chart(f"{measure_label(m0, agg0)} by {GRAIN_NAME[grain]}",
                                   [period_label(i, grain) for i in s.index],
                                   [{"name": measure_label(m0, agg0), "data": _clean(s.values)}]))
    if m0 and agg0 == "sum" and prof["dimensions"]:
        dim = next((d for d in prof["dimensions"] if d not in plan.filters and 2 <= prof["columns"][d]["nunique"] <= 30), None)
        if dim:
            g = group_agg(df, dim, m0, "sum").sort_values(ascending=False)
            if len(g) and g.sum() > 0:
                r.insights.append(f"Biggest contributor by {dim}: {b(g.index[0])} ({g.iloc[0] / g.sum():.0%}).")
    if m0 and agg0 in ("sum", "mean") and len(df) > 1:
        r.insights.append(f"Across {len(df):,} records the average {m0} is {fmt(df[m0].mean())} (median {fmt(df[m0].median())}).")
    return r


def do_breakdown(plan, table, catalog, top_n: int | None = None) -> Result:
    prof = table.profile
    df, desc = apply_filters(table.df, plan, prof, skip_cols=set(plan.dimensions[:1]) if top_n is None else set())
    df = ensure_dims(df, plan)
    r = Result(filters_applied=desc)
    if df.empty:
        r.headline = "No rows match those filters."
        return r
    dim = plan.dimensions[0]
    measures = plan.measures[:2] or [None]
    agg = plan.agg if measures[0] else "count"
    if agg == "nunique":
        agg = "sum"
    for mi, m in enumerate(measures):
        a = agg if m else "count"
        mlabel = measure_label(m, a)
        pf = is_pct_col(m, df[m]) if m else False
        s = group_agg(df, dim, m, a).dropna()
        is_period = isinstance(s.index, pd.PeriodIndex)
        if is_period:
            s = s.sort_index()
            s.index = [period_label(p.start_time, {"D": "D", "W": "W", "M": "M", "Q": "Q", "Y": "Y"}.get(p.freqstr[0], "M"))
                       for p in s.index]
        if dim in plan.filters and len(plan.filters[dim]) > 1:
            s = s[s.index.isin(plan.filters[dim])]
        ordered = _ordered_dim(df, dim) and top_n is None
        s_sorted = s.sort_values(ascending=(plan.direction == "bottom" and top_n is not None))
        if top_n is not None:
            shown = s_sorted.head(top_n)
            s_rank = s.sort_values(ascending=False)
        else:
            shown = (s if is_period else s.sort_index()) if ordered else _top_other(s_sorted, MAX_CATS, a)
            s_rank = s.sort_values(ascending=False)
        if mi == 0:
            r.insights += breakdown_insights(s_rank, dim, mlabel, a, pf) if top_n is None else []
            if top_n is not None:
                total = s.sum()
                word = "lowest" if plan.direction == "bottom" else "highest"
                lead = shown.index[0]
                share = f" ({shown.iloc[0] / total:.0%} of total)" if a in ("sum", "count") and total > 0 and shown.iloc[0] > 0 else ""
                if top_n == 1:
                    r.headline = f"{b(lead)} has the {word} {mlabel.lower()}: {b(fmt(shown.iloc[0], pf))}{share}."
                    if len(s_sorted) > 1:
                        nxt = s_sorted.index[1]
                        r.insights.append(f"Next is {b(nxt)} with {fmt(s_sorted.iloc[1], pf)} — a gap of {fmt(abs(shown.iloc[0] - s_sorted.iloc[1]), pf)}.")
                    rank = (s.rank(ascending=False)).astype(int)
                    r.insights.append(f"{lead} ranks #{rank[lead]} of {len(s)} {dim} values.")
                else:
                    r.headline = f"{'Bottom' if plan.direction == 'bottom' else 'Top'} {len(shown)} {dim} by {mlabel.lower()}."
                    if a in ("sum", "count") and total > 0 and (s >= 0).all():
                        r.insights.append(f"Together they account for {b(f'{shown.sum() / total:.0%}')} of the total {fmt(total, pf)} across {len(s)} {dim} values.")
                    r.insights.append(f"#1 {b(lead)} ({fmt(shown.iloc[0], pf)}) vs #{len(shown)} {b(shown.index[-1])} ({fmt(shown.iloc[-1], pf)}).")
                    avg = s.mean()
                    above = (shown > avg).sum() if plan.direction != "bottom" else (shown < avg).sum()
                    r.insights.append(f"The average {dim} sits at {fmt(avg, pf)}; {above} of these are {'above' if plan.direction != 'bottom' else 'below'} it.")
            else:
                r.kpis = [{"label": mlabel if a not in ("sum", "count") else f"{mlabel} (all {dim})",
                           "value": fmt(s.sum() if a in ("sum", "count") else aggregate(df, m, a), pf)},
                          {"label": f"{dim} values", "value": f"{len(s):,}"},
                          {"label": f"Leader: {s_rank.index[0]}", "value": fmt(s_rank.iloc[0], pf),
                           "sub": f"{s_rank.iloc[0] / s.sum():.0%} share" if a in ("sum", "count") and s.sum() > 0 and (s >= 0).all() else None}]
                r.headline = f"{mlabel} by {dim}" + (f" ({'; '.join(desc)})" if desc else "") + \
                             f": {b(shown.index[0] if not ordered else s_rank.index[0])} leads."
        title = f"{mlabel} by {dim}" if top_n is None else f"{'Bottom' if plan.direction == 'bottom' else 'Top'} {len(shown)} {dim} by {mlabel.lower()}"
        r.charts.append(bar_chart(title, shown.index, shown.values, mlabel, horizontal=None if not ordered else False, pct_fmt=pf))
        if mi == 0:
            tot = s.sum() if a in ("sum", "count") else None
            tdf = pd.DataFrame({dim: shown.index.astype(str), mlabel: _clean(shown.values)})
            if tot:
                tdf["Share"] = [f"{v / tot:.1%}" if v is not None else "" for v in tdf[mlabel]]
            r.table = df_to_table(tdf)
    # second dimension -> stacked view
    if len(plan.dimensions) > 1 and top_n is None:
        d2 = plan.dimensions[1]
        m = measures[0]
        a = agg if m else "count"
        piv = group_agg(df, [dim, d2], m, a).unstack(d2).fillna(0)
        keep_rows = piv.sum(axis=1).sort_values(ascending=False).head(MAX_CATS).index
        keep_cols = piv.sum(axis=0).sort_values(ascending=False).head(8).index
        piv = piv.loc[keep_rows, keep_cols]
        r.charts.insert(0, {"type": "stacked", "title": f"{measure_label(m, a)} by {dim} and {d2}",
                            "labels": [str(x) for x in piv.index],
                            "series": [{"name": str(c), "data": _clean(piv[c].values)} for c in piv.columns],
                            "format": "number"})
        best = piv.stack().idxmax()
        r.insights.append(f"Strongest combination: {b(best[0])} × {b(best[1])} ({fmt(piv.stack().max())}).")
    return r


def do_top_n(plan, table, catalog) -> Result:
    return do_breakdown(plan, table, catalog, top_n=max(1, min(plan.n, 50)))


def do_trend(plan, table, catalog) -> Result:
    prof = table.profile
    df, desc = apply_filters(table.df, plan, prof)
    r = Result(filters_applied=desc)
    dc = plan.date_col
    if df.empty or df[dc].notna().sum() < 2:
        r.headline = "Not enough dated rows to show a trend."
        return r
    m = plan.measures[0] if plan.measures else None
    a = plan.agg if m else "count"
    if a in ("max", "min", "nunique"):
        a = "sum" if m else "count"
    grain = plan.grain or auto_grain(df[dc])
    mlabel = measure_label(m, a)
    pf = is_pct_col(m, df[m]) if m else False
    s = trim_partial_first(df, dc, grain, time_series(df, dc, m, a, grain))
    partial = last_period_partial(df, dc, grain, s)
    labels = [period_label(i, grain) for i in s.index]
    series = [{"name": mlabel, "data": _clean(s.values)}]
    dim = plan.dimensions[0] if plan.dimensions else None
    if dim and dim in df.columns:
        tops = group_agg(df, dim, m, a).sort_values(ascending=False).head(5).index
        series = []
        for v in tops:
            sv = time_series(df[df[dim] == v], dc, m, a, grain).reindex(s.index)
            series.append({"name": str(v), "data": _clean(sv.values)})
    r.charts.append(line_chart(f"{mlabel} by {GRAIN_NAME[grain]}" + (f" — top {len(series)} {dim}" if dim else ""), labels, series, pf))
    cl = FC.clean_grain_series(df, dc, m, a, grain, s)
    r.insights = trend_insights(s, grain, mlabel, pf, partial, cl.series, cl.outliers)
    full = s.iloc[:-1] if partial else s
    ch = pct(full.iloc[-1], full.iloc[0]) if len(full) > 1 else None
    tr, _ = trend_stats(cl.series.reindex(full.index), grain)
    if tr is not None:
        # direction from the robust trend, not from two end points that may be a spike or a seasonal peak
        direction = "flat" if (tr.p_value >= 0.2 or abs(tr.pct_per_period) < 0.002) else ("up" if tr.slope > 0 else "down")
    else:
        direction = "up" if (ch or 0) > 0.02 else ("down" if (ch or 0) < -0.02 else "flat")
    r.headline = f"{mlabel} is {b({'up': 'trending up', 'down': 'trending down', 'flat': 'broadly flat'}[direction])} " \
                 f"over {len(full)} {GRAIN_NAME[grain]}s" + (f" ({'; '.join(desc)})" if desc else "") + "."
    if dim and len(series) > 1:
        growth = []
        for sr in series:
            vals = [v for v in sr["data"] if v is not None]
            if len(vals) >= 4:
                h = max(1, len(vals) // 4)
                g = pct(np.mean(vals[-h:]), np.mean(vals[:h]))
                if g is not None:
                    growth.append((sr["name"], g))
        if growth:
            fast = max(growth, key=lambda t: t[1])
            slow = min(growth, key=lambda t: t[1])
            r.insights.append(f"Fastest growing {dim}: {b(fast[0])} ({fmt_change(fast[1])} start→end); slowest: {b(slow[0])} ({fmt_change(slow[1])}).")
    r.kpis = [{"label": f"Latest {GRAIN_NAME[grain]}", "value": fmt(full.iloc[-1], pf), "sub": period_label(full.index[-1], grain)},
              {"label": f"{GRAIN_NAME[grain].title()}ly average", "value": fmt(full.mean(), pf)},
              {"label": "Change over period", "value": fmt_change(ch, mark=False), "delta_dir": sentiment(ch)}]
    r.table = df_to_table(pd.DataFrame({GRAIN_NAME[grain].title(): labels, mlabel: _clean(s.values)}))
    return r


def do_compare(plan, table, catalog) -> Result:
    prof = table.profile
    multi = [c for c, v in plan.filters.items() if len(v) >= 2]
    m = plan.measures[0] if plan.measures else None
    a = plan.agg if m and plan.agg not in ("max", "min", "nunique") else ("sum" if m else "count")
    mlabel = measure_label(m, a)
    dc = plan.date_col
    groups: list[tuple[str, pd.DataFrame]] = []
    r_note = None
    if multi:
        col = multi[0]
        base, desc = apply_filters(table.df, plan, prof, skip_cols={col})
        groups = [(str(v), base[base[col] == v]) for v in plan.filters[col]]
        what = col
    elif len(plan.years) >= 2 and dc:
        base, desc = apply_filters(table.df, plan, prof, skip_years=True)
        years = sorted(plan.years)
        latest = base[base[dc].dt.year == years[-1]][dc].max()
        if pd.notna(latest) and latest < pd.Timestamp(latest.year, 12, 24):
            cutoff = (latest.month, latest.day)
            md_ = base[dc].dt.month * 100 + base[dc].dt.day
            base = base[md_ <= cutoff[0] * 100 + cutoff[1]]
            r_note = (f"{years[-1]} data ends {latest:%d %b}, so every year is compared over the same dates "
                      f"(1 Jan – {latest:%d %b}).")
        groups = [(str(y), base[base[dc].dt.year == y]) for y in years]
        what = "year"
    elif plan.time_range and dc:
        cur, desc = apply_filters(table.df, plan, prof)
        if cur.empty:
            return Result(headline="No rows in that period.")
        rest, _ = apply_filters(table.df, plan, prof, skip_time=True)
        tr = plan.time_range
        if tr["type"] in ("this", "ytd"):
            off = {"Y": pd.DateOffset(years=1), "Q": pd.DateOffset(months=3), "M": pd.DateOffset(months=1),
                   "W": pd.DateOffset(weeks=1), "D": pd.DateOffset(days=1)}[tr["unit"]]
            lo, hi = cur[dc].min() - off, cur[dc].max() - off
            prev = rest[(rest[dc] >= lo) & (rest[dc] <= hi)]
            prev_label = f"Same dates, previous {GRAIN_NAME[tr['unit']]}"
            r_note = f"Compared {cur[dc].min():%d %b %Y}–{cur[dc].max():%d %b %Y} with {lo:%d %b %Y}–{hi:%d %b %Y} so both periods cover the same days."
        else:
            span = cur[dc].max() - cur[dc].min() + pd.Timedelta(days=1)
            start = cur[dc].min()
            prev = rest[(rest[dc] < start) & (rest[dc] >= start - span)]
            prev_label, r_note = "Previous period", None
        groups = [(prev_label, prev), (tr.get("label", "Selected period"), cur)]
        what = "period"
    elif len(plan.measures) >= 2:
        df, desc = apply_filters(table.df, plan, prof)
        r = Result(filters_applied=desc, headline=f"{plan.measures[0]} vs {plan.measures[1]}")
        for mm in plan.measures[:4]:
            r.kpis.append({"label": measure_label(mm, a), "value": fmt(aggregate(df, mm, a))})
        sub = plan.__class__(**{**plan.__dict__, "intent": "correlation"})
        rc = do_correlation(sub, table, catalog)
        r.insights, r.charts = rc.insights, rc.charts
        return r
    else:
        return do_breakdown(plan, table, catalog)

    r = Result(filters_applied=desc)
    if r_note:
        r.notes.append(r_note)
    vals = [(name, aggregate(g, m, a) if len(g) else 0) for name, g in groups]
    pf = is_pct_col(m, table.df[m]) if m else False
    for name, v in vals:
        r.kpis.append({"label": f"{name}", "value": fmt(v, pf), "sub": mlabel})
    (n1, v1), (n2, v2) = vals[0], vals[-1]
    if what in ("year", "period"):
        ch = pct(v2, v1)
        r.headline = f"{mlabel}: {b(n2)} is {b(fmt_change(ch))} vs {b(n1)} ({fmt(v2, pf)} vs {fmt(v1, pf)})."
        r.kpis[-1].update(_kpi_delta(ch))
    else:
        hi = max(vals, key=lambda t: t[1])
        lo = min(vals, key=lambda t: t[1])
        diff = pct(hi[1], lo[1])
        r.headline = f"{b(hi[0])} beats {b(lo[0])} on {mlabel.lower()} by {b(fmt(hi[1] - lo[1], pf))}" + \
                     (f" ({diff:.0%} higher)." if diff is not None and abs(diff) < 10 else ".")
    r.charts.append(bar_chart(f"{mlabel} by {what}", [n for n, _ in vals], [v for _, v in vals], mlabel, horizontal=False, pct_fmt=pf))
    # secondary metrics side by side
    others = [x for x in prof["measures"] if x != m][:3]
    rows = []
    for name, g in groups:
        row = [name, len(g), fmt(aggregate(g, m, a), pf) if len(g) else "–"]
        row += [(fmt(g[o].mean(), True) if is_pct_col(o, g[o]) else fmt(g[o].sum())) if len(g) else "–" for o in others]
        rows.append(row)
    r.table = {"columns": [what.title(), "Rows", mlabel] + [f"{'Avg' if is_pct_col(o, table.df[o]) else 'Total'} {o}" for o in others], "rows": rows}
    for o in others[:2]:
        po = is_pct_col(o, table.df[o])
        ov = [(n, g[o].mean() if po else g[o].sum()) for n, g in groups if len(g)]
        if len(ov) >= 2:
            c = pct(ov[-1][1], ov[0][1])
            r.insights.append(f"On {'avg ' if po else ''}{o}: {ov[-1][0]} {fmt(ov[-1][1], po)} vs {ov[0][0]} {fmt(ov[0][1], po)} ({fmt_change(c, polarity_of(o, table))}).")
    # how each group trends
    if dc and what != "period":
        grain = "M" if what == "year" else auto_grain(pd.concat([g[dc] for _, g in groups]))
        series = []
        if what == "year":
            labels = [pd.Timestamp(2000, i, 1).strftime("%b") for i in range(1, 13)]
            for name, g in groups:
                s = time_series(g, dc, m, a, "M") if len(g) else pd.Series(dtype=float)
                by = s.groupby(s.index.month).sum().reindex(range(1, 13)) if len(s) else pd.Series([None] * 12)
                series.append({"name": name, "data": _clean(by.values)})
            if len(series) == 2:
                pairs_ = [(lab, x - y) for lab, x, y in zip(labels, series[1]["data"], series[0]["data"]) if x is not None and y is not None and (x or y)]
                if not pairs_:
                    pairs_ = [("–", 0)]
                best_m, bd = max(pairs_, key=lambda t: t[1])
                worst_m, wd = min(pairs_, key=lambda t: t[1])
                d = np.array([bd, wd])
                r.insights.append(f"Largest gain month: {b(best_m)} ({fmt(d.max())}); weakest month: {b(worst_m)} ({fmt(d.min())}).")
        else:
            allg = pd.concat([g for _, g in groups])
            base_s = time_series(allg, dc, m, a, grain)
            labels = [period_label(i, grain) for i in base_s.index]
            for name, g in groups:
                s = time_series(g, dc, m, a, grain).reindex(base_s.index)
                series.append({"name": name, "data": _clean(s.values)})
            wins = sum(1 for x, y in zip(series[0]["data"], series[-1]["data"]) if (x or 0) > (y or 0))
            r.insights.append(f"{groups[0][0]} was ahead of {groups[-1][0]} in {wins} of {len(labels)} {GRAIN_NAME[grain]}s.")
        r.charts.append(line_chart(f"{mlabel} — {' vs '.join(n for n, _ in groups)}", labels, series, pf))
    return r


def do_distribution(plan, table, catalog) -> Result:
    prof = table.profile
    df, desc = apply_filters(table.df, plan, prof)
    r = Result(filters_applied=desc)
    m = plan.measures[0] if plan.measures else None
    if m is None:
        dim = plan.dimensions[0] if plan.dimensions else (prof["dimensions"][0] if prof["dimensions"] else None)
        if not dim:
            r.headline = "No numeric or category columns to profile."
            return r
        vc = df[dim].value_counts()
        shown = _top_other(vc, MAX_CATS, "count")
        r.headline = f"{dim} has {len(vc)} distinct values; {b(vc.index[0])} is most common ({vc.iloc[0] / vc.sum():.0%})."
        r.charts.append(bar_chart(f"Records by {dim}", shown.index, shown.values, "Records"))
        r.insights = breakdown_insights(vc, dim, "Number of records", "count", False)
        return r
    s = df[m].dropna().astype(float)
    if s.empty:
        r.headline = f"{m} has no values here."
        return r
    pf = is_pct_col(m, s)
    q1, med, q3 = s.quantile([0.25, 0.5, 0.75])
    iqr = q3 - q1
    out = s[(s < q1 - 1.5 * iqr) | (s > q3 + 1.5 * iqr)]
    skew = float(s.skew()) if len(s) > 2 else 0
    r.kpis = [{"label": "Mean", "value": fmt(s.mean(), pf)}, {"label": "Median", "value": fmt(med, pf)},
              {"label": "Std dev", "value": fmt(s.std(), pf)}, {"label": "Range", "value": f"{fmt(s.min(), pf)} – {fmt(s.max(), pf)}"}]
    r.headline = f"Typical {m} is {b(fmt(med, pf))} (median); half of all records fall between {fmt(q1, pf)} and {fmt(q3, pf)}."
    if abs(skew) > 1:
        r.insights.append(f"The distribution is {b('right-skewed' if skew > 0 else 'left-skewed')} (skew {skew:.1f}): "
                          f"the mean ({fmt(s.mean(), pf)}) is pulled {'above' if skew > 0 else 'below'} the median by a few {'large' if skew > 0 else 'small'} values.")
    else:
        r.insights.append(f"The distribution is fairly symmetric (skew {skew:.1f}).")
    r.insights.append(f"{b(len(out))} outlier records ({len(out) / len(s):.1%}) sit outside {fmt(q1 - 1.5 * iqr, pf)} – {fmt(q3 + 1.5 * iqr, pf)}.")
    if (s >= 0).all() and s.sum() > 0 and len(s) >= 20:
        top10 = s.sort_values(ascending=False).head(max(1, len(s) // 10)).sum() / s.sum()
        r.insights.append(f"The top 10% of records hold {b(f'{top10:.0%}')} of total {m}.")
    if (s < 0).any():
        r.insights.append(f"{(s < 0).mean():.0%} of records have a negative {m}.")
    lo, hi = s.quantile([0.005, 0.995])
    clipped = s[(s >= lo) & (s <= hi)]
    counts, edges = np.histogram(clipped, bins=min(30, max(8, int(np.sqrt(len(clipped))))))
    labels = [f"{fmt(edges[i], pf)}–{fmt(edges[i + 1], pf)}" for i in range(len(counts))]
    r.charts.append({"type": "histogram", "title": f"Distribution of {m} (middle 99%)", "labels": labels,
                     "series": [{"name": "Records", "data": counts.tolist()}], "format": "number"})
    if plan.dimensions:
        dim = plan.dimensions[0]
        g = df.groupby(dim)[m].median().sort_values(ascending=False).head(MAX_CATS)
        r.charts.append(bar_chart(f"Median {m} by {dim}", g.index, g.values, f"Median {m}", pct_fmt=pf))
    return r


def _strength(r):
    a = abs(r)
    return "no meaningful" if a < 0.1 else "a weak" if a < 0.3 else "a moderate" if a < 0.5 else "a strong" if a < 0.7 else "a very strong"


def do_correlation(plan, table, catalog) -> Result:
    prof = table.profile
    df, desc = apply_filters(table.df, plan, prof)
    r = Result(filters_applied=desc)
    measures = [m for m in prof["measures"] if df[m].notna().sum() > 5 and df[m].std() > 0]
    if len(plan.measures) >= 2:
        x, y = plan.measures[0], plan.measures[1]
        d = df[[x, y]].dropna()
        if len(d) < 5:
            r.headline = "Not enough data points to measure a relationship."
            return r
        pr, sr = d[x].corr(d[y]), d[x].corr(d[y], method="spearman")
        slope, inter = np.polyfit(d[x], d[y], 1)
        r.headline = f"There is {b(_strength(pr))} {'positive' if pr > 0 else 'negative'} relationship between {x} and {y} (r = {pr:.2f})."
        r.insights.append(f"Each +1 in {x} goes with about {b(f'{slope:+.3g}')} in {y} on average (linear fit; R² = {pr ** 2:.2f}).")
        if abs(sr - pr) > 0.15:
            r.insights.append(f"Rank correlation is {sr:.2f}, so the link is {'more consistent than linear' if abs(sr) > abs(pr) else 'driven by a few extreme points'}.")
        try:
            bins = pd.qcut(d[x], 4, duplicates="drop")
            qb = d.groupby(bins, observed=True)[y].mean()
            if len(qb) >= 2:
                r.insights.append(f"Rows in the lowest quarter of {x} average {fmt(qb.iloc[0])} {y}; the highest quarter averages {fmt(qb.iloc[-1])}.")
        except ValueError:
            pass
        r.insights.append("Correlation shows that the two move together. It does not prove that one causes the other.")
        sample = d.sample(min(len(d), 1500), random_state=1)
        xs = np.linspace(d[x].min(), d[x].max(), 20)
        r.charts.append({"type": "scatter", "title": f"{y} vs {x}", "x_title": x, "y_title": y,
                         "series": [{"name": "Records", "points": [[float(a_), float(b_)] for a_, b_ in sample.values]},
                                    {"name": "Trend", "line": [[float(a_), float(slope * a_ + inter)] for a_ in xs]}]})
        r.kpis = [{"label": "Pearson r", "value": f"{pr:.2f}"}, {"label": "Spearman ρ", "value": f"{sr:.2f}"},
                  {"label": "Points", "value": f"{len(d):,}"}]
        return r
    target = plan.measures[0] if plan.measures else None
    if target is None:
        if len(measures) < 2:
            r.headline = "This table needs at least two numeric columns to look for relationships."
            return r
        c = df[measures].corr()
        pairs = [(a_, b_, c.loc[a_, b_]) for i, a_ in enumerate(measures) for b_ in measures[i + 1:] if not pd.isna(c.loc[a_, b_])]
        pairs.sort(key=lambda t: -abs(t[2]))
        r.headline = f"Strongest relationship: {b(pairs[0][0])} and {b(pairs[0][1])} (r = {pairs[0][2]:.2f})." if pairs else "No relationships found."
        r.insights = [f"{a_} ↔ {b_}: {_strength(v)} {'positive' if v > 0 else 'negative'} link (r = {v:.2f})." for a_, b_, v in pairs[:5]]
        top = pairs[:12]
        r.charts.append(bar_chart("Correlation strength (r)", [f"{a_} ↔ {b_}" for a_, b_, _ in top], [v for *_, v in top], "r", horizontal=True))
        return r
    # key-driver analysis for one target: random forest on other measures + low-cardinality dimensions
    feats_num = [m for m in measures if m != target]
    feats_cat = [d for d in prof["dimensions"] if 2 <= prof["columns"][d]["nunique"] <= 30][:8]
    d = df[[target] + feats_num + feats_cat].dropna(subset=[target])
    if len(d) < 30 or not (feats_num or feats_cat):
        r.headline = f"Not enough data to find drivers of {target}."
        return r
    d = d.sample(min(len(d), 20000), random_state=1)
    X = pd.get_dummies(d[feats_num + feats_cat], columns=feats_cat, dummy_na=False).fillna(0)
    rf = RandomForestRegressor(n_estimators=120, max_depth=8, random_state=1, n_jobs=-1).fit(X, d[target])
    imp = pd.Series(rf.feature_importances_, index=X.columns)
    agg_imp = {}
    for f in feats_num + feats_cat:
        cols = [c for c in X.columns if c == f or c.startswith(f + "_")]
        agg_imp[f] = imp[cols].sum()
    imp_s = pd.Series(agg_imp).sort_values(ascending=False)
    r2 = rf.score(X, d[target])
    r.headline = f"Top drivers of {b(target)}: " + ", ".join(b(i) for i in imp_s.index[:3]) + "."
    for f, v in imp_s.head(5).items():
        if f in feats_num:
            cr = d[f].corr(d[target])
            r.insights.append(f"{b(f)} — {v:.0%} of the model's importance; {_strength(cr)} {'positive' if cr > 0 else 'negative'} link (r = {cr:.2f}).")
        else:
            means = d.groupby(f)[target].mean().sort_values()
            r.insights.append(f"{b(f)} — {v:.0%} importance; average {target} ranges from {fmt(means.iloc[0])} ({means.index[0]}) to {fmt(means.iloc[-1])} ({means.index[-1]}).")
    r.insights.append(f"A random-forest model built on these fields explains about {r2:.0%} of the variation in {target} (in-sample).")
    r.charts.append(bar_chart(f"What drives {target} (feature importance)", imp_s.index[:12], imp_s.values[:12], "Importance", horizontal=True, pct_fmt=True))
    return r


def do_anomaly(plan, table, catalog) -> Result:
    prof = table.profile
    df, desc = apply_filters(table.df, plan, prof)
    r = Result(filters_applied=desc)
    m = plan.measures[0] if plan.measures else prof["primary_measure"]
    a = "sum" if m else "count"
    dc = plan.date_col
    if dc and df[dc].notna().sum() > 20:
        span = (df[dc].max() - df[dc].min()).days
        grain = plan.grain or ("D" if span <= 400 else "W" if span <= 365 * 4 else "M")
        s = trim_partial_first(df, dc, grain, time_series(df, dc, m, a, grain).astype(float))
        if grain == "D":
            s = s.fillna(0)
        win = {"D": 15, "W": 9, "M": 7}.get(grain, 5)
        base = s.rolling(win, center=True, min_periods=3).median()
        resid = s - base
        mad = (resid - resid.median()).abs().median() * 1.4826
        z = resid / (mad if mad > 0 else (resid.std() or 1))
        flag = z.abs() > 3.5
        if last_period_partial(df, dc, grain, s):
            flag.iloc[-1] = False
        an = s[flag]
        mlabel = measure_label(m, a)
        labels = [period_label(i, grain) for i in s.index]
        r.headline = (f"Found {b(len(an))} unusual {GRAIN_NAME[grain]}s in {mlabel.lower()}." if len(an)
                      else f"No unusual {GRAIN_NAME[grain]}s in {mlabel.lower()} — the series looks normal.")
        top = z[flag].abs().sort_values(ascending=False).head(6)
        for idx in top.index:
            v, e = s[idx], base[idx]
            kind = "Spike" if v > e else "Drop"
            r.insights.append(f"{kind} on {b(period_label(idx, grain))}: {fmt(v)} vs ~{fmt(e)} expected ({fmt_change(pct(v, e))}).")
        r.charts.append({"type": "line", "title": f"{mlabel} by {GRAIN_NAME[grain]} with anomalies", "labels": labels, "format": "number",
                         "series": [{"name": mlabel, "data": _clean(s.values)},
                                    {"name": "Expected", "data": _clean(base.values), "style": "dashed"},
                                    {"name": "Anomaly", "data": [float(v) if f else None for v, f in zip(s.values, flag.values)], "style": "points"}]})
        if len(an) and prof["dimensions"]:
            idx = top.index[0]
            dim = next((d_ for d_ in prof["dimensions"] if 2 <= prof["columns"][d_]["nunique"] <= 30), None)
            if dim:
                p = df[dc].dt.to_period({"D": "D", "W": "W", "M": "M"}[grain])
                cur = group_agg(df[p == pd.Period(idx, {"D": "D", "W": "W", "M": "M"}[grain])], dim, m, a)
                norm_ = group_agg(df, dim, m, a) / max(len(s), 1)
                diff = (cur - norm_.reindex(cur.index)).sort_values(key=abs, ascending=False)
                if len(diff):
                    r.insights.append(f"The biggest anomaly ({period_label(idx, grain)}) was driven mostly by {dim} = {b(diff.index[0])}.")
    else:
        measures = [x for x in prof["measures"] if df[x].notna().any()][:10]
        if not measures:
            r.headline = "No numeric columns to scan for anomalies."
            return r
        d = df[measures].fillna(df[measures].median())
        iso = IsolationForest(contamination="auto", random_state=1).fit(d)
        score = -iso.score_samples(d)
        out = df.assign(_anomaly_score=score).sort_values("_anomaly_score", ascending=False)
        n_out = int((iso.predict(d) == -1).sum())
        r.headline = f"An Isolation Forest flagged {b(n_out)} unusual records ({n_out / len(df):.1%})."
        r.table = df_to_table(out.drop(columns="_anomaly_score").head(15))
        for x in measures[:4]:
            q1, q3 = df[x].quantile([0.25, 0.75])
            k = ((df[x] < q1 - 3 * (q3 - q1)) | (df[x] > q3 + 3 * (q3 - q1))).sum()
            if k:
                r.insights.append(f"{b(x)}: {k} extreme values (max {fmt(df[x].max())}, typical {fmt(df[x].median())}).")
    # data quality
    dup = int(table.df.duplicated().sum())
    nulls = {c: i["nulls"] for c, i in prof["columns"].items() if i["nulls"]}
    if dup:
        r.insights.append(f"Data quality: {b(dup)} fully duplicated rows.")
    if nulls:
        c = max(nulls, key=nulls.get)
        r.insights.append(f"Data quality: {len(nulls)} columns have blanks (worst: {c}, {nulls[c] / prof['rows']:.0%}).")
    return r


def do_forecast(plan, table, catalog) -> Result:
    """Backtested forecast: several models compete on recent history; the most accurate (or a blend) wins.
    One-off days are taken out first; a period in progress gets a run-rate nowcast."""
    prof = table.profile
    df, desc = apply_filters(table.df, plan, prof, skip_time=True)
    r = Result(filters_applied=desc)
    dc = plan.date_col
    m = plan.measures[0] if plan.measures else None
    a = "sum" if m else "count"
    if plan.agg == "mean" and m:
        a = "mean"
    grain = plan.horizon[1] if plan.horizon else (plan.grain or ("M" if auto_grain(df[dc]) in ("M", "Q", "Y") else auto_grain(df[dc])))
    if grain == "Y" and df[dc].dt.year.nunique() < 4:
        grain = "M"
    h_default = {"M": 6, "Q": 4, "W": 12, "D": 30, "Y": 2}[grain]
    h = plan.horizon[0] if plan.horizon else h_default
    if plan.horizon and plan.horizon[1] == "Y" and grain == "M":
        h = 12 * plan.horizon[0]
    s_all = trim_partial_first(df, dc, grain, time_series(df, dc, m, a, grain))
    partial = last_period_partial(df, dc, grain, s_all)
    s = s_all.iloc[:-1] if partial else s_all
    s = s.fillna(0) if a in ("sum", "count") else s.interpolate()
    if len(s) < 6:
        r.headline = f"Need at least 6 {GRAIN_NAME[grain]}s of history to forecast; this data has {len(s)}."
        return r
    additive = a in ("sum", "count")
    cl = FC.clean_grain_series(df, dc, m, a, grain, s)
    nonneg = bool((s >= 0).all())
    res = FC.forecast(cl.series.values, h, grain, nonneg=nonneg)
    pred, lo, hi = res.values, res.low, res.high
    freq = {"M": "MS", "Q": "QS", "W": "W-MON", "D": "D", "Y": "YS"}[grain]
    fut = pd.date_range(s.index[-1], periods=h + 1, freq=freq)[1:]
    mlabel = measure_label(m, a)
    gname = GRAIN_NAME[grain]

    # a period in progress: where will it land?
    nc = None
    if partial and additive and cl.daily_raw is not None:
        p_start = s_all.index[-1]
        p_end = (pd.Period(p_start, {"W": "W-SUN", "M": "M", "Q": "Q", "Y": "Y"}[grain]).end_time.normalize()
                 if grain != "D" else p_start)
        nc = FC.nowcast(cl.daily_clean, cl.daily_raw, p_start, p_end)
        if nc:
            # the period in progress is covered by the nowcast; forecast the h periods after it
            res = FC.forecast(cl.series.values, h + 1, grain, nonneg=nonneg)
            pred, lo, hi = res.values[1:], res.low[1:], res.high[1:]
            fut = pd.date_range(p_start, periods=h + 1, freq=freq)[1:]

    hist = s.iloc[-max(24, h * 3):]
    labels = [period_label(i, grain) for i in hist.index] + [period_label(i, grain) for i in fut]
    nh = len(hist)
    pad = [None] * (nh - 1)
    join = float(hist.iloc[-1])
    lo_c = np.clip(lo, 0, None) if nonneg else lo
    r.charts.append({"type": "line", "title": f"{mlabel}: actuals and {h}-{gname} forecast", "labels": labels, "format": "number",
                     "series": [{"name": "Actual", "data": _clean(hist.values) + [None] * h},
                                {"name": "Forecast", "data": pad + [join] + _clean(pred), "style": "dashed"},
                                {"name": "80% range (high)", "data": pad + [join] + _clean(hi), "style": "band_upper"},
                                {"name": "80% range (low)", "data": pad + [join] + _clean(lo_c), "style": "band_lower"}]})
    nxt = pred.sum() if additive else pred.mean()
    prev = s.iloc[-h:].sum() if additive else s.iloc[-h:].mean()
    ch = pct(nxt, prev)
    yoy = None
    period = FC.SEASON.get(grain, 1)
    if additive and grain in ("M", "Q", "W") and len(s) >= period + h:
        ly = s.iloc[len(s) - period: len(s) - period + h]
        if len(ly) == h:
            yoy = pct(nxt, ly.sum())
    word = "Total" if additive else "Average"
    unit = plural_unit(h, gname)
    if res.seasonal_used and yoy is not None:
        r.headline = f"Forecast: {b(fmt(nxt))} {mlabel.lower()} over the next {unit} " \
                     f"({fmt_change(yoy)} vs the same {unit} a year earlier)."
    else:
        r.headline = f"Forecast: {b(fmt(nxt))} {mlabel.lower()} over the next {unit} " \
                     f"({fmt_change(ch)} vs the previous {unit})."
    acc = f"{max(0.0, 1 - res.wape):.0%}" if res.wape is not None else "–"
    r.kpis = [{"label": f"Next {unit} ({word.lower()})", "value": fmt(nxt), **_kpi_delta(yoy if res.seasonal_used and yoy is not None else ch)},
              {"label": f"Next {gname}", "value": fmt(pred[0]), "sub": period_label(fut[0], grain)},
              {"label": "Backtest accuracy", "value": acc,
               "sub": f"tested on last {res.backtests} {gname}s" if res.backtests else "not enough history to test"}]
    if nc:
        r.kpis.insert(0, {"label": f"This {gname} (on pace)", "value": fmt(nc.projected), "sub": f"{fmt(nc.booked)} booked so far"})
        r.insights.append(f"{period_label(s_all.index[-1], grain)} is in progress: {b(fmt(nc.booked))} booked in the first "
                          f"{nc.days_done} of {nc.days_total} days, on pace for about {b(fmt(nc.projected))} "
                          f"(likely {fmt(nc.low)}–{fmt(nc.high)}).")
    if res.wape is not None:
        r.insights.append(f"Model chosen by backtest: {b(res.method)}. Tested on the last {res.backtests} {gname}s it was off by "
                          f"{res.wape:.1%} on average — {b(res.accuracy_label)} accuracy.")
        others = [x for x in res.leaderboard if x["model"] != ("blend of the top 3" if res.method.startswith("blend") else res.method)][:2]
        if others:
            r.insights.append("Also tested: " + "; ".join(f"{x['model']} ({x['error_pct']:.1f}% error)" for x in others) + ".")
    else:
        r.insights.append(f"Model: {b(res.method)} (not enough history to backtest).")
    r.insights.append(f"Next {gname} ({period_label(fut[0], grain)}): about {b(fmt(pred[0]))}, likely between "
                      f"{fmt(lo_c[0])} and {fmt(hi[0])} (80% range from past forecast errors).")
    if yoy is not None and not res.seasonal_used:
        r.insights.append(f"Compared with the same {unit} a year earlier: {fmt_change(yoy)}.")
    elif res.seasonal_used:
        r.insights.append(f"A repeating seasonal pattern is built into the forecast; vs the previous {unit}: {fmt_change(ch)}.")
    excl = cl.outliers
    if excl:
        o = excl[0]
        more = f" and {len(excl) - 1} other one-off day{'s' if len(excl) > 2 else ''}" if len(excl) > 1 else ""
        r.insights.append(f"Left out of the model: a one-off day on {b(o.date.strftime('%d %b %Y'))} "
                          f"({'+' if o.excess >= 0 else ''}{fmt(o.excess)} vs a normal day){more}. Recurring events such as yearly sales peaks are kept.")
    pk = int(np.argmax(pred))
    r.insights.append(f"Highest forecast {gname}: {b(period_label(fut[pk], grain))} ({fmt(pred[pk])}).")
    r.insights.append("Forecasts assume past patterns continue. Promotions, price changes or market shocks are not modelled.")
    r.table = df_to_table(pd.DataFrame({"Period": [period_label(i, grain) for i in fut], "Forecast": _clean(pred),
                                        "Low (80%)": _clean(lo_c), "High (80%)": _clean(hi)}))
    return r


def do_show_rows(plan, table, catalog) -> Result:
    prof = table.profile
    df, desc = apply_filters(table.df, plan, prof)
    n = max(1, min(plan.n if plan.n != 5 else 25, 200))
    if plan.measures:
        df = df.sort_values(plan.measures[0], ascending=plan.direction == "bottom")
    cols = list(dict.fromkeys(plan.dimensions + plan.measures + list(plan.filters.keys())))
    if len(cols) >= 2:
        cols += [c for c in df.columns if c not in cols][: max(0, 8 - len(cols))]
        df = df[cols]
    r = Result(filters_applied=desc, headline=f"{len(df):,} matching rows" + (f" ({'; '.join(desc)})" if desc else "") + f" — showing {min(n, len(df))}.")
    r.table = df_to_table(df, n)
    if plan.measures and len(df):
        m = plan.measures[0]
        r.kpis = [{"label": f"Total {m}", "value": fmt(df[m].sum())}, {"label": f"Average {m}", "value": fmt(df[m].mean())},
                  {"label": "Rows", "value": f"{len(df):,}"}]
    return r


def do_overview(plan, table, catalog) -> Result:
    if plan.group and not plan.filters:
        names = catalog.groups().get(plan.group, [])
        r = Result(headline=f"Summary of {b(plan.group)} — {len(names)} view(s).")
        for n in names[:6]:
            t = catalog.get(n)
            sub = plan.__class__(**{**plan.__dict__, "table": n, "group": None, "measures": [], "dimensions": [],
                                    "date_col": t.profile["dates"][0] if t.profile["dates"] else None})
            sr = _table_overview(sub, t, compact=True)
            short = n.split(" / ")[-1].split(" - ")[-1] if n != plan.group else n
            r.insights.append(f"**{short}** — " + strip_marks(sr.headline).split(": ", 1)[-1])
            r.insights += sr.insights[:2]
            if sr.charts:
                c = dict(sr.charts[0])
                c["title"] = f"{short}: {c['title']}"
                r.charts.append(c)
            k = dict(sr.kpis[1] if len(sr.kpis) > 1 else sr.kpis[0])
            k["sub"] = short
            r.kpis.append(k)
        if len(names) > 6:
            r.notes.append(f"Showing the first 6 of {len(names)} views.")
        return r
    return _table_overview(plan, table)


def _table_overview(plan, table, compact=False) -> Result:
    prof = table.profile
    df, desc = apply_filters(table.df, plan, prof)
    r = Result(filters_applied=desc)
    if df.empty:
        r.headline = "No rows match those filters."
        return r
    m = plan.measures[0] if plan.measures else prof["primary_measure"]
    dc = plan.date_col if plan.date_col in df.columns else (prof["dates"][0] if prof["dates"] else None)
    dims = [d for d in prof["dimensions"] if 2 <= prof["columns"][d]["nunique"] <= 30 and d not in plan.filters]
    scope = f" for {'; '.join(desc)}" if desc else ""
    r.kpis.append({"label": "Records", "value": f"{len(df):,}"})
    if m:
        tot = df[m].sum()
        k = {"label": f"Total {m}", "value": fmt(tot)}
        if desc:
            whole = table.df[m].sum()
            if whole:
                k["sub"] = f"{tot / whole:.1%} of all"
        r.kpis.append(k)
        for o in [x for x in prof["measures"] if x != m][:2]:
            r.kpis.append({"label": f"Total {o}" if not is_pct_col(o, df[o]) else f"Avg {o}",
                           "value": fmt(df[o].sum()) if not is_pct_col(o, df[o]) else fmt(df[o].mean(), True)})
    if dc and df[dc].notna().any():
        r.kpis.append({"label": "Date range", "value": f"{df[dc].min():%d %b %Y} – {df[dc].max():%d %b %Y}"})
    r.headline = f"{table.name}{scope}: {len(df):,} records" + (f", total {m} {b(fmt(df[m].sum()))}" if m else "") + "."
    sub = plan.__class__(**{**plan.__dict__, "measures": [m] if m else [], "dimensions": [], "agg": "sum", "grain": None})
    if dc and df[dc].notna().sum() > 10:
        tr = do_trend(sub, table, None)
        r.insights += tr.insights[:3 if not compact else 2]
        r.charts += tr.charts
    if dims:
        bsub = plan.__class__(**{**sub.__dict__, "dimensions": [dims[0]]})
        br = do_breakdown(bsub, table, None)
        r.insights += br.insights[:2]
        r.charts += br.charts[:1]
        if len(dims) > 1 and not compact:
            bsub2 = plan.__class__(**{**sub.__dict__, "dimensions": [dims[1]]})
            br2 = do_breakdown(bsub2, table, None)
            r.insights += br2.insights[:1]
            r.charts += br2.charts[:1]
    if not compact:
        meas = [x for x in prof["measures"] if df[x].std() > 0]
        if len(meas) >= 2:
            c = df[meas].corr()
            pairs = [(a_, b_, c.loc[a_, b_]) for i, a_ in enumerate(meas) for b_ in meas[i + 1:] if not pd.isna(c.loc[a_, b_])]
            if pairs:
                a_, b_, v = max(pairs, key=lambda t: abs(t[2]))
                if abs(v) >= 0.3:
                    r.insights.append(f"{b(a_)} and {b(b_)} move together ({_strength(v)} link, r = {v:.2f}).")
        if dc and m and df[dc].notna().sum() > 30:
            an = do_anomaly(sub, table, None)
            if an.insights and "unusual" in an.headline and not an.headline.startswith("No"):
                r.insights.append(an.headline + " " + an.insights[0])
    if not dc and not dims and m:
        dr = do_distribution(sub, table, None)
        r.insights += dr.insights[:2]
        r.charts += dr.charts[:1]
    return r


INTENT_FN = {
    "help": do_help, "list_tables": do_list_tables, "describe": do_describe, "overview": do_overview,
    "aggregate": do_aggregate, "breakdown": do_breakdown, "top_n": do_top_n, "trend": do_trend,
    "compare": do_compare, "distribution": do_distribution, "correlation": do_correlation,
    "anomaly": do_anomaly, "forecast": do_forecast, "show_rows": do_show_rows,
}
