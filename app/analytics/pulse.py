"""Pulse-style metric insights (in the spirit of Tableau Pulse / Tableau Next).

A *metric* = a measure + an aggregation + a date column (+ the dimensions it can be broken down by).
For a metric we compute the current period (period-to-date), compare it with the previous period or the
same period last year, and generate ranked insight cards:

  Period-over-period change · Top drivers / detractors · Unusual change · Record high / low
  Trend change / current trend · Top contributors · Concentrated contribution
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from . import forecasting as FC
from .common import (GRAIN_NAME, LOWER_BETTER, change_words, fmt, in_every, is_pct_col, period_label, time_series, tone,
                     trim_partial_first)

PERIOD = {"D": "D", "W": "W", "M": "M", "Q": "Q", "Y": "Y"}
INSIGHT_LABEL = {
    "pop": "Period over period change", "drivers": "Top drivers", "detractors": "Top detractors",
    "unusual": "Unusual change", "record_high": "Record high", "record_low": "Record low",
    "trend_change": "Trend change", "trend": "Current trend", "contributors": "Top contributors",
    "concentration": "Concentrated contribution", "movers": "Biggest movers", "pace": "On pace for",
}


@dataclass
class Metric:
    id: str
    name: str
    table: str
    measure: str | None
    agg: str
    date_col: str
    dims: list = field(default_factory=list)
    polarity: int = 1

    def to_json(self):
        return asdict(self)


def _title(col: str) -> str:
    return re.sub(r"\s+", " ", str(col).replace("_", " ")).strip().title()


def native_step(dates: pd.Series) -> pd.Timedelta:
    u = pd.Series(dates.dropna().unique()).sort_values()
    if len(u) < 3:
        return pd.Timedelta(days=1)
    st = u.diff().median()
    return st if pd.notna(st) and st > pd.Timedelta(days=1) else pd.Timedelta(days=1)


def allowed_grains(dates: pd.Series) -> list[str]:
    d = native_step(dates).days
    span = (dates.max() - dates.min()).days if dates.notna().any() else 0
    g = ["Q", "Y"] if d >= 80 else ["M", "Q", "Y"] if d >= 25 else ["W", "M", "Q", "Y"] if d >= 6 else ["D", "W", "M", "Q", "Y"]
    return [x for x in g if not (x == "Y" and span < 365 * 2)] or g


def default_grain(dates: pd.Series) -> str:
    g = allowed_grains(dates)
    return "M" if "M" in g else g[0]


def make_metric(table, measure: str | None, agg: str | None = None, date_col: str | None = None,
                dims: list | None = None) -> Metric | None:
    prof = table.profile
    dc = date_col or (prof["dates"][0] if prof["dates"] else None)
    if not dc:
        return None
    if measure is None:
        agg, name = "count", f"Number of {table.name.split('.')[-1].split('/')[-1].strip().replace('_', ' ').lower()}"
    else:
        agg = agg if agg in ("sum", "mean", "count", "median") else ("mean" if is_pct_col(measure, table.df[measure]) else "sum")
        name = ("Avg " if agg == "mean" else "Median " if agg == "median" else "") + _title(measure)
    good_dims = [d for d in prof["dimensions"] if 2 <= prof["columns"][d]["nunique"] <= 50]
    dims = list(dict.fromkeys([d for d in (dims or []) if d in table.df.columns] + good_dims))[:5]
    pol = -1 if measure and LOWER_BETTER.search(measure) else 1
    if measure and measure in (getattr(table, "directions", None) or {}):
        pol = table.directions[measure]       # set explicitly in the connection's rules
    mid = re.sub(r"[^a-z0-9]+", "-", f"{table.name}-{measure or 'count'}-{agg}".lower()).strip("-")
    return Metric(mid, name, table.name, measure, agg, dc, dims, pol)


def define_metrics(catalog, per_table: int = 4) -> list[Metric]:
    out = []
    for t in sorted(catalog.tables.values(), key=lambda x: -len(x.df)):
        prof = t.profile
        if not prof["dates"] or t.df[prof["dates"][0]].notna().sum() < 10:
            continue
        ms = [m for m in prof["measures"] if t.df[m].nunique() > 1][:per_table]
        if prof["primary_measure"] in ms:
            ms.remove(prof["primary_measure"])
            ms.insert(0, prof["primary_measure"])
        for m in ms:
            mt = make_metric(t, m)
            if mt:
                out.append(mt)
        has_id = any(i["role"] == "id" for i in prof["columns"].values())
        if len(t.df) >= 100 and t.kind != "combined" and has_id:
            mt = make_metric(t, None)
            if mt:
                out.append(mt)
    return out


# ------------------------------------------------------------------ periods
def _value(df: pd.DataFrame, m: Metric) -> float:
    if df.empty:
        return 0.0 if m.agg in ("sum", "count") else np.nan
    if m.agg == "count" or m.measure is None:
        return float(len(df))
    return float(getattr(df[m.measure], m.agg)())


def periods(df: pd.DataFrame, m: Metric, grain: str, compare: str):
    d = df[m.date_col]
    anchor = d.max()
    step = native_step(d)
    covered_end = anchor + step - pd.Timedelta(days=1)      # monthly data dated the 1st covers the whole month
    p = anchor.to_period(PERIOD[grain])
    cur_start, p_end = p.start_time, p.end_time.normalize()
    cur_end = min(covered_end.normalize(), p_end)
    full = cur_end >= p_end
    span = cur_end - cur_start
    if compare == "yoy":
        off = pd.DateOffset(years=1)
        prev_start, prev_end = cur_start - off, cur_end - off
        prev_name = f"same period last year ({period_label(prev_start, grain)})"
    else:
        pp = p - 1
        prev_start = pp.start_time
        prev_end = min(prev_start + span, pp.end_time.normalize())
        if full:
            prev_end = pp.end_time.normalize()
        prev_name = f"previous {GRAIN_NAME[grain]} ({period_label(prev_start, grain)})"
    one = pd.Timedelta(days=1)
    cur_mask = (d >= cur_start) & (d < cur_end + one)
    prev_mask = (d >= prev_start) & (d < prev_end + one)
    label = period_label(cur_start, grain) + ("" if full else f" to date (through {cur_end:%d %b})")
    return cur_mask, prev_mask, label, prev_name, full


# ------------------------------------------------------------------ card helpers
def _card(kind, title, text, score, chart=None, sentiment="neutral"):
    return {"type": kind, "label": INSIGHT_LABEL.get(kind, kind), "title": title, "text": text,
            "score": round(float(score), 3), "chart": chart, "sentiment": sentiment}


def _chg(p):
    return f"{p:+.1%}" if p is not None and np.isfinite(p) else "n/a"


def _sent(delta, pol):
    if delta is None or not np.isfinite(delta) or abs(delta) < 1e-12:
        return "neutral"
    return "good" if delta * pol > 0 else "bad"


def _series(df, m, grain):
    s = time_series(df, m.date_col, m.measure, m.agg if m.measure else "count", grain)
    return trim_partial_first(df, m.date_col, grain, s)


def _complete(s, full_current):
    return s if full_current else s.iloc[:-1]


# ------------------------------------------------------------------ main
def analyze(df: pd.DataFrame, m: Metric, grain: str | None = None, compare: str = "prev",
            dims_priority: list | None = None, pct_fmt: bool | None = None) -> dict:
    df = df.dropna(subset=[m.date_col])
    if df.empty:
        return {}
    grain = grain if grain in allowed_grains(df[m.date_col]) else default_grain(df[m.date_col])
    pf = pct_fmt if pct_fmt is not None else (bool(m.measure) and is_pct_col(m.measure, df[m.measure]))
    F = lambda v: fmt(v, pf)  # noqa: E731
    gname = GRAIN_NAME[grain]
    cur_mask, prev_mask, cur_label, prev_name, full = periods(df, m, grain, compare)
    cur_df, prev_df = df[cur_mask], df[prev_mask]
    cur, prev = _value(cur_df, m), _value(prev_df, m)
    delta = cur - prev if np.isfinite(prev) else None
    pct = (delta / abs(prev)) if delta is not None and prev not in (0,) and np.isfinite(prev) else None
    sentiment = _sent(delta, m.polarity)
    s = _series(df, m, grain)
    spark = s.iloc[-13:]
    cards = []

    # 1. period over period
    if delta is not None:
        word = "up" if delta > 0 else "down" if delta < 0 else "flat"
        mag = f"{abs(delta) * 100:.1f} pts" if pf else f"{abs(pct or 0):.1%}"
        if word == "flat":
            text = f"{m.name} is **{F(cur)}** for {cur_label}, the same as the {prev_name}."
        elif pf:
            text = (f"{m.name} is **{F(cur)}** for {cur_label}, "
                    f"{tone(f'{word} {abs(delta) * 100:.1f} percentage points', sentiment)} from {F(prev)} in the {prev_name}.")
        else:
            text = (f"{m.name} is **{F(cur)}** for {cur_label}, {tone(f'{word} {abs(pct or 0):.1%}', sentiment) if pct is not None else word} "
                    f"({tone(_fmt_signed(delta, pf), sentiment)}) compared with the {prev_name}, which was {F(prev)}."
                    + (f" {_plain_ratio(pct)}" if _plain_ratio(pct) else ""))
        cards.append(_card("pop", f"{m.name} is {word} {mag} vs {prev_name.split(' (')[0]}" if word != "flat" else f"{m.name} is flat vs {prev_name.split(' (')[0]}",
                           text,
                           0.5 + min(abs(pct or 0), 1) * 0.4, sentiment=sentiment,
                           chart={"type": "bar", "title": "", "labels": [prev_name.split("(")[-1].rstrip(")"), cur_label.split(" to date")[0] + (" (to date)" if not full else "")],
                                  "series": [{"name": m.name, "data": [prev, cur]}], "format": "percent" if pf else "number"}))

    # one-off days (a bulk order, a data glitch) can create or hide the whole change: show the change without them
    additive_m = m.agg in ("sum", "count") or m.measure is None
    cl = FC.clean_grain_series(df, m.date_col, m.measure, m.agg if m.measure else "count", grain, s) if additive_m else None
    if cl and cl.outliers and delta is not None and cards and cards[0]["type"] == "pop":
        dmin, dmax = df[m.date_col][cur_mask].min(), df[m.date_col][cur_mask].max()
        pmin, pmax = df[m.date_col][prev_mask].min(), df[m.date_col][prev_mask].max()
        oc = [o for o in cl.outliers if pd.notna(dmin) and dmin.normalize() <= o.date <= dmax]
        op = [o for o in cl.outliers if pd.notna(pmin) and pmin.normalize() <= o.date <= pmax]
        if oc or op:
            adj_cur, adj_prev = cur - sum(o.excess for o in oc), prev - sum(o.excess for o in op)
            if adj_prev:
                adj = (adj_cur - adj_prev) / abs(adj_prev)
                if pct is None or abs(adj - pct) >= 0.03:
                    o = (oc or op)[0]
                    cards[0]["text"] += (f" Excluding a one-off day on {o.date:%d %b %Y} ({'+' if o.excess >= 0 else ''}{F(o.excess)} vs a normal day)"
                                         f" in the {'current' if oc else 'earlier'} period, the underlying change is {change_words(adj, m.polarity)}.")
                    cards[0]["underlying_pct"] = adj

    # period in progress: project where it lands
    if not full and additive_m and cl is not None and cl.daily_raw is not None and grain != "D":
        p_start = df[m.date_col][cur_mask].min().to_period(PERIOD[grain]).start_time
        p_end = p_start.to_period(PERIOD[grain]).end_time.normalize()
        nc = FC.nowcast(cl.daily_clean, cl.daily_raw, p_start, p_end)
        if nc:
            ref = _value(df[(df[m.date_col] >= (p_start.to_period(PERIOD[grain]) - 1).start_time) & (df[m.date_col] < p_start)], m)
            vs = (nc.projected - ref) / abs(ref) if ref else None
            cards.append(_card("pace", f"{m.name} is on pace for {F(nc.projected)} this {gname}",
                               f"With **{F(nc.booked)}** booked in the first {nc.days_done} of {nc.days_total} days and a typical day for each "
                               f"remaining weekday, {period_label(p_start, grain)} should land around **{F(nc.projected)}** "
                               f"(likely {F(nc.low)} – {F(nc.high)})" + (f", {change_words(vs, m.polarity)} on the full previous {gname}." if vs is not None else "."),
                               0.7, None, _sent(vs, m.polarity) if vs is not None else "neutral"))

    comp = _complete(s, full).dropna()
    # the trend card is judged without one-off days; unusual / record cards keep the raw values on purpose
    comp_t = _complete(cl.series, full).dropna() if cl is not None else comp
    # 2. unusual change (last complete period vs trend-based expectation)
    if len(comp) >= 8:
        # expectation from history without one-off days (a past spike must not make a normal period look low)
        hist = comp_t.reindex(comp.index).fillna(comp).iloc[-25:-1]
        x = np.arange(len(hist))
        coef = np.polyfit(x, hist.values.astype(float), 1)
        fit = np.polyval(coef, x)
        sd = float(np.std(hist.values - fit)) or float(hist.std()) or 1.0
        v = float(comp.iloc[-1])
        exp = float(np.polyval(coef, len(hist)))
        z = (v - exp) / sd
        if abs(z) >= 2:
            hl = "high" if z > 0 else "low"
            win = comp.iloc[-13:]
            xs = np.arange(len(comp) - len(win), len(comp)) - (len(comp) - 1 - len(hist))
            expected_line = np.polyval(coef, xs)
            cards.append(_card("unusual", f"{period_label(comp.index[-1], grain)} was unusually {hl}",
                               f"{m.name} reached {tone(F(v), _sent(z, m.polarity))} in {period_label(comp.index[-1], grain)}, well {'above' if z > 0 else 'below'} "
                               f"the expected range of {F(exp - 2 * sd)} – {F(exp + 2 * sd)} based on the recent trend"
                               + (f" ({change_words((v - exp) / abs(exp), m.polarity)} on the expected {F(exp)})." if exp and not pf else "."),
                               0.78 + min(abs(z) / 20, 0.15), sentiment=_sent(z, m.polarity),
                               chart={"type": "line", "title": "", "labels": [period_label(i, grain) for i in win.index],
                                      "format": "percent" if pf else "number",
                                      "series": [{"name": m.name, "data": [float(a) for a in win.values]},
                                                 {"name": "Expected", "data": [float(a) for a in expected_line], "style": "dashed"},
                                                 {"name": "80% range (high)", "data": [float(a + 2 * sd) for a in expected_line], "style": "band_upper"},
                                                 {"name": "80% range (low)", "data": [float(a - 2 * sd) for a in expected_line], "style": "band_lower"}]}))

    # 3. record high / low
    if len(comp) >= 6:
        last_v = comp.iloc[-1]
        lab = period_label(comp.index[-1], grain)
        win = comp.iloc[-13:]
        ch = {"type": "bar", "title": "", "labels": [period_label(i, grain) for i in win.index],
              "series": [{"name": m.name, "data": [float(a) for a in win.values]}], "format": "percent" if pf else "number",
              "highlight": len(win) - 1}
        if last_v > comp.iloc[:-1].max():
            prior = comp.iloc[:-1]
            cards.append(_card("record_high", f"Record high in {lab}",
                               f"{lab} was the highest {gname} on record for {m.name} at {tone(F(last_v), _sent(1, m.polarity))}, beating "
                               f"{period_label(prior.idxmax(), grain)} ({F(prior.max())}).", 0.8, ch, _sent(1, m.polarity)))
        elif last_v < comp.iloc[:-1].min():
            prior = comp.iloc[:-1]
            cards.append(_card("record_low", f"Record low in {lab}",
                               f"{lab} was the lowest {gname} on record for {m.name} at {tone(F(last_v), _sent(-1, m.polarity))}, below "
                               f"{period_label(prior.idxmin(), grain)} ({F(prior.min())}).", 0.8, ch, _sent(-1, m.polarity)))

    # 4. trend change / current trend
    if len(comp_t) >= 6:
        k = min(6, len(comp_t) // 2)
        rec, bef = comp_t.iloc[-k:], comp_t.iloc[-2 * k:-k]
        mean_ = abs(float(comp_t.iloc[-2 * k:].mean())) or 1.0
        # Theil-Sen: one odd period cannot swing the slope the way a least-squares line can
        s_rec = FC.theil_sen(np.arange(k, dtype=float), rec.values.astype(float))[0] / mean_
        s_bef = FC.theil_sen(np.arange(len(bef), dtype=float), bef.values.astype(float))[0] / mean_ if len(bef) >= 3 else None
        win = comp_t.iloc[-2 * k:]
        fit_rec = np.polyval(np.polyfit(np.arange(k), rec.values.astype(float), 1), np.arange(k))
        ch = {"type": "line", "title": "", "labels": [period_label(i, grain) for i in win.index], "format": "percent" if pf else "number",
              "series": [{"name": m.name, "data": [float(a) for a in win.values]},
                         {"name": f"Last {k} {gname}s trend", "data": [None] * (len(win) - k) + [float(a) for a in fit_rec], "style": "dashed"}]}
        direction = "rising" if s_rec > 0.005 else "falling" if s_rec < -0.005 else "flat"
        # a rate moves in percentage points a period; an amount in % a period
        _rate = (lambda sl: f"{_dir(sl)} about {abs(sl * mean_) * 100:.2f} percentage points a {gname}") if pf else \
            (lambda sl: f"{_dir(sl)} about {abs(sl):.1%} a {gname}")
        if s_bef is not None and np.sign(s_rec) != np.sign(s_bef) and abs(s_rec) > 0.01 and abs(s_bef) > 0.01:
            cards.append(_card("trend_change", f"{m.name} has turned {'upward' if s_rec > 0 else 'downward'}",
                               f"Over the last {k} {gname}s {m.name} has been "
                               f"{tone(_rate(s_rec), _sent(s_rec, m.polarity))}, "
                               f"after {tone(_rate(s_bef), _sent(s_bef, m.polarity))} in the {k} {gname}s before.",
                               0.72, ch, _sent(s_rec, m.polarity)))
        else:
            cards.append(_card("trend", f"{m.name} is {direction} over the last {k} {gname}s",
                               f"Over the last {k} complete {gname}s, {m.name} has been "
                               + (f"{tone(_rate(s_rec), _sent(s_rec, m.polarity))} on average."
                                  if direction != "flat" else "flat, with no clear direction."),
                               0.42 + min(abs(s_rec) * 3, 0.2), ch, _sent(s_rec, m.polarity) if direction != "flat" else "neutral"))

    # 5. drivers / detractors and 6. contributors / concentration (per dimension)
    dims = list(dict.fromkeys([d for d in (dims_priority or []) if d in df.columns] + m.dims))[:5]
    additive = m.agg in ("sum", "count")
    best_drv = None
    for dim in dims:
        if additive and delta is not None and abs(delta) > 0 and len(prev_df):
            if m.measure is None:
                cb, pb = cur_df.groupby(dim).size(), prev_df.groupby(dim).size()
            else:
                cb, pb = cur_df.groupby(dim)[m.measure].sum(), prev_df.groupby(dim)[m.measure].sum()
            dd = cb.sub(pb, fill_value=0).sort_values()
            same = dd[np.sign(dd) == np.sign(delta)].abs().sort_values(ascending=False)
            if len(same):
                expl = float(same.iloc[0] / abs(delta)) + (10 if dim in (dims_priority or [])[:1] else 0)
                if best_drv is None or expl > best_drv[0]:
                    best_drv = (expl, dim, dd, dim)
        elif not additive and delta is not None:
            cm = cur_df.groupby(dim)[m.measure].mean()
            pm = prev_df.groupby(dim)[m.measure].mean()
            dd = cm.sub(pm).dropna().sort_values()
            if len(dd) >= 2 and (best_drv is None):
                best_drv = (0, dim, dd, dim)
    if best_drv:
        _, dim, dd, _ = best_drv
        show = pd.concat([dd.head(4), dd.tail(4)])
        show = show[~show.index.duplicated()].sort_values(ascending=False)
        chart = {"type": "hbar", "title": "", "labels": [str(i) for i in show.index],
                 "series": [{"name": f"Change in {m.name}", "data": [float(v) for v in show.values]}], "format": "percent" if pf else "number",
                 "diverging": True}
        if additive:
            up = dd[dd > 0].sort_values(ascending=False)
            dn = dd[dd < 0].sort_values()
            lead = up if delta > 0 else dn
            kind = "drivers" if delta > 0 else "detractors"
            T = lambda v: tone(_fmt_signed(v, pf), _sent(v, m.polarity))  # noqa: E731
            names = ", ".join(f"**{i}** ({T(v)})" for i, v in lead.head(3).items())
            other = dn if delta > 0 else up
            tail = f" Partly offset by {', '.join(f'{i} ({T(v)})' for i, v in other.head(2).items())}." if len(other) else ""
            share = float(lead.iloc[0] / delta) if len(lead) and delta else 0
            if share > 1.2 and len(other):
                # small net change hiding large offsetting moves
                cards.append(_card(kind, f"Big offsetting moves by {dim}",
                                   f"The net change of {T(delta)} hides larger shifts by {dim}: "
                                   f"{', '.join(f'**{i}** ({T(v)})' for i, v in up.head(2).items())} went up while "
                                   f"{', '.join(f'**{i}** ({T(v)})' for i, v in dn.head(2).items())} went down.",
                                   0.6, chart, "neutral"))
            else:
                cards.append(_card(kind, f"{lead.index[0]} {'drove' if delta > 0 else 'drove the drop in'} {m.name}" if len(lead) else f"Change by {dim}",
                                   f"By {dim}, the {'increase' if delta > 0 else 'decrease'} of {T(delta)} came mostly from {names}"
                                   f"{f' — {lead.index[0]} alone accounts for **{min(share, 1):.0%}** of it' if len(lead) and 0 < share <= 1 else ''}.{tail}",
                                   0.66 + min(share, 1) * 0.12, chart, _sent(delta, m.polarity)))
        else:
            hi, lo = dd.index[-1], dd.index[0]
            T = lambda v: tone(_fmt_signed(v, pf), _sent(v, m.polarity))  # noqa: E731
            lo_txt = (f"**{lo}** fell the most ({T(dd.iloc[0])})" if dd.iloc[0] < 0
                      else f"**{lo}** changed the least ({T(dd.iloc[0])})")
            hi_txt = (f"**{hi}** rose the most ({T(dd.iloc[-1])})" if dd.iloc[-1] > 0
                      else f"**{hi}** fell the least ({T(dd.iloc[-1])})")
            cards.append(_card("movers", f"{hi} moved the most" if dd.iloc[-1] > 0 else f"{lo} moved the most",
                               f"By {dim}, {hi_txt} and {lo_txt} compared with the {prev_name}.", 0.55, chart, "neutral"))

    if additive and dims and len(cur_df):
        dim = dims[0]
        cb = (cur_df.groupby(dim).size() if m.measure is None else cur_df.groupby(dim)[m.measure].sum()).sort_values(ascending=False)
        tot = cb.sum()
        if tot > 0 and (cb >= 0).all() and len(cb) >= 2:
            sh = cb / tot
            top = cb.head(8)
            chart = {"type": "hbar", "title": "", "labels": [str(i) for i in top.index],
                     "series": [{"name": m.name, "data": [float(v) for v in top.values]}], "format": "percent" if pf else "number"}
            rest = ", ".join(f"{i} ({sh[i]:.0%})" for i in cb.index[1:3])
            cards.append(_card("contributors", f"{cb.index[0]} is the top contributor",
                               f"In {cur_label}, **{cb.index[0]}** contributes **{sh.iloc[0]:.0%}** of {m.name} by {dim} ({in_every(sh.iloc[0])})" +
                               (f", followed by {rest}." if rest else "."), 0.4, chart))
            if sh.iloc[0] >= 0.5 and len(cb) >= 3:
                cards.append(_card("concentration", f"{m.name} depends heavily on {cb.index[0]}",
                                   f"**{cb.index[0]}** accounts for {tone(f'{sh.iloc[0]:.0%}', 'bad')} of {m.name} in {cur_label} ({in_every(sh.iloc[0])}). "
                                   f"Any change there moves the whole metric — the other {len(cb) - 1} {dim} values share the rest.",
                                   0.62, None, "bad"))

    cards.sort(key=lambda c: -c["score"])
    # pop always first, it anchors the story
    cards.sort(key=lambda c: c["type"] != "pop")
    summary = _summary(cards)
    return {
        "metric": m.to_json(), "grain": grain, "grain_name": gname, "compare": compare,
        "allowed_grains": allowed_grains(df[m.date_col]),
        "value": cur, "value_fmt": F(cur), "prev": prev, "prev_fmt": F(prev), "delta": delta,
        "delta_fmt": _fmt_signed(delta, pf) if delta is not None else None,
        "pct": pct, "pct_fmt": _chg(pct), "sentiment": sentiment, "period_label": cur_label,
        "compare_label": prev_name, "complete": full,
        "spark": {"labels": [period_label(i, grain) for i in spark.index], "values": [None if pd.isna(v) else float(v) for v in spark.values]},
        "cards": cards, "summary": summary,
        "headline": next((c["text"] for c in cards if c["type"] not in ("pop",)), cards[0]["text"] if cards else ""),
    }


def _dir(x) -> str:
    return "rising" if x > 0 else "falling"


def _plain_ratio(p) -> str:
    """Big percentages in everyday words: +150% is 'about 2.5 times', -60% is 'less than half'."""
    if p is None or not np.isfinite(p):
        return ""
    if p >= 0.9:
        return f"That is about **{1 + p:.1f} times** the earlier level."
    if p <= -0.5:
        return f"That is {'less than half' if p < -0.5 else 'half'} the earlier level."
    return ""


def _fmt_signed(v, pf):
    return (f"{v * 100:+.1f} pts" if pf else ("+" if v >= 0 else "") + fmt(v, pf))


def _summary(cards: list[dict]) -> list[str]:
    """2–3 sentence story, Pulse-style: change → why → what's notable."""
    out = []
    pick = {c["type"]: c for c in cards}
    if "pop" in pick:
        out.append(pick["pop"]["text"])
    for k in ("drivers", "detractors", "movers"):
        if k in pick:
            out.append(pick[k]["text"])
            break
    for k in ("unusual", "record_high", "record_low", "trend_change", "concentration", "trend"):
        if k in pick:
            out.append(pick[k]["text"])
            break
    return out
