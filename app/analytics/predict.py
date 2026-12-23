"""Predictions and business insights beyond single questions.

    metric_forecasts   every metric forecast for the next periods (backtested model tournament, 80% ranges)
    customer_outlook   per customer / account: probability of going quiet and expected spend in the next 90 days,
                       learned from the company's own history (features as of a past cut-off, labelled by what
                       happened next, then applied to today). Gradient boosting vs linear, cross-validated.
    what_if            "what happens to profit if discount drops 5 points?" — scenario on a trained driver model
    growth_breakdown   why a measure changed: number of orders vs value per order vs mix across a dimension
    profit_leaks       segment combinations that lose money, and how profit behaves by discount band

All functions return JSON-safe dicts with `findings` in business language, `model` metadata and `charts`.
Results are cached for 15 minutes per table version, so pages stay fast on a small host.
"""
from __future__ import annotations

import re
import threading
import time
import warnings
from itertools import combinations

import numpy as np
import pandas as pd

from . import ml
from .common import fmt, period_label, time_series

RNG = 42
_CACHE: dict = {}
_LOCK = threading.Lock()
TTL = 6 * 3600          # keys include the DataFrame identity, so reloaded data never hits an old entry
PROFIT = re.compile(r"profit|margin|contribution|ebit|net", re.I)
DISCOUNT = re.compile(r"discount|rebate|markdown", re.I)


from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as _Timeout  # noqa: E402

_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="models")
_INFLIGHT: dict = {}


class Pending(Exception):
    """The model is still computing; its result will be cached when it finishes."""


def cached(key: tuple, fn, timeout: float | None = None):
    """Cached result for `key`. With `timeout`, waits at most that long and raises Pending otherwise; the work
    carries on in the background and fills the cache, so the next request is instant. One computation per key."""
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < TTL:
            return hit[1]
        fut = _INFLIGHT.get(key)
        if fut is None:
            fut = Future()
            _INFLIGHT[key] = fut
            owner = True
        else:
            owner = False
    if owner:
        def work():
            try:
                val = fn()
                with _LOCK:
                    _CACHE[key] = (time.time(), val)
                    if len(_CACHE) > 300:
                        for k, _ in sorted(_CACHE.items(), key=lambda kv: kv[1][0])[:60]:
                            _CACHE.pop(k, None)
                fut.set_result(val)
            except BaseException as e:  # noqa: BLE001
                fut.set_exception(e)
            finally:
                with _LOCK:
                    _INFLIGHT.pop(key, None)
        if timeout is None:
            work()
        else:
            _POOL.submit(work)
    try:
        return fut.result(timeout=timeout)
    except _Timeout:
        raise Pending(key[0]) from None


def tkey(table) -> tuple:
    return (table.name, len(table.df), table.df.shape[1], getattr(table, "uid", None) or id(table.df))


def cached_call(name: str, table, fn, timeout: float | None = None, **args):
    """Shared cache for the Predict page, the agent and the start-up warm-up."""
    key = (name,) + tkey(table) + tuple(sorted((k, v) for k, v in args.items() if v not in (None, "")))
    return cached(key, fn, timeout)


def catalog_key(catalog) -> tuple:
    return tuple(sorted(tkey(t) for t in catalog.tables.values()))


def main_table(catalog):
    good = [t for t in catalog.tables.values() if t.profile.get("dates") and t.profile.get("measures")]
    pool = good or list(catalog.tables.values())
    return max(pool, key=lambda t: len(t.df)) if pool else None


def profit_col(table) -> str | None:
    return next((m for m in table.profile.get("measures", []) if PROFIT.search(m)), None)


# ------------------------------------------------------------------ 1. forecasts for every metric
def metric_forecasts(catalog, periods: int = 3, limit: int = 8) -> list[dict]:
    from .pulse import define_metrics
    out = []
    for m in define_metrics(catalog):
        if m.agg not in ("sum", "count") or len(out) >= limit:
            continue
        t = catalog.get(m.table)
        span = (t.df[m.date_col].max() - t.df[m.date_col].min()).days
        grain = "M" if span > 400 else "W" if span > 90 else "D"
        try:
            r = ml.forecast_metric(t, m.measure, m.date_col, periods=periods, grain=grain, count=m.measure is None)
        except Exception as e:  # noqa: BLE001
            r = {"error": str(e)[:150]}
        if r.get("error"):
            continue
        s = r["charts"][0]
        first = r["forecast"][0]
        out.append({"id": m.id, "name": m.name, "table": m.table, "grain": r["grain"], "periods": periods,
                    "next": first, "forecast": r["forecast"], "total": r["total"],
                    "change_vs_previous_pct": r["change_vs_previous_pct"], "quality": r["model"]["quality"],
                    "error_pct": None if r["model"]["score"] is None else round(r["model"]["score"] * 100, 1),
                    "method": r["model"]["name"], "polarity": m.polarity, "chart": {**s, "title": m.name},
                    "finding": f"{m.name}: {fmt(r['total'])} expected over the next {periods} "
                               f"{ {'M': 'months', 'W': 'weeks', 'D': 'days'}[r['grain']] }"
                               + (f" ({r['change_vs_previous_pct']:+.1f}% vs the previous {periods})." if r["change_vs_previous_pct"] is not None else ".")})
    return out


# ------------------------------------------------------------------ 2. customer outlook (churn risk + expected value)
def _entity_features(d: pd.DataFrame, ent: str, date: str, meas: str, as_of: pd.Timestamp, disc: str | None,
                     window: int) -> pd.DataFrame:
    d = d[d[date] <= as_of]
    g = d.groupby(ent)
    f = pd.DataFrame(index=g.size().index)
    f["recency_days"] = (as_of - g[date].max()).dt.days
    f["tenure_days"] = (as_of - g[date].min()).dt.days
    f["orders"] = g.size()
    f["value"] = g[meas].sum()
    f["avg_order_value"] = f["value"] / f["orders"]
    last = d[d[date] > as_of - pd.Timedelta(days=window)].groupby(ent)
    prev = d[(d[date] <= as_of - pd.Timedelta(days=window)) & (d[date] > as_of - pd.Timedelta(days=2 * window))].groupby(ent)
    f["orders_last_window"] = last.size().reindex(f.index, fill_value=0)
    f["value_last_window"] = last[meas].sum().reindex(f.index, fill_value=0.0)
    f["value_prev_window"] = prev[meas].sum().reindex(f.index, fill_value=0.0)
    f["momentum"] = (f["value_last_window"] + 1) / (f["value_prev_window"] + 1)
    yr = d[(d[date] <= as_of - pd.Timedelta(days=window)) & (d[date] > as_of - pd.Timedelta(days=window + 365))].groupby(ent)
    f["usual_window_value"] = yr[meas].sum().reindex(f.index, fill_value=0.0) * window / 365
    gaps = d.sort_values(date).groupby(ent)[date].diff().dt.days
    f["avg_gap_days"] = gaps.groupby(d[ent]).mean().reindex(f.index).fillna(f["tenure_days"])
    f["overdue_ratio"] = f["recency_days"] / (f["avg_gap_days"] + 1)
    if disc:
        f["avg_discount"] = g[disc].mean()
    return f.replace([np.inf, -np.inf], np.nan).fillna(0.0)


def customer_outlook(table, entity: str | None = None, measure: str | None = None, date_col: str | None = None,
                     horizon_days: int = 90) -> dict:
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
    from sklearn.linear_model import LogisticRegression, RidgeCV
    from sklearn.model_selection import KFold, StratifiedKFold, cross_val_predict, cross_val_score
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    df, prof = table.df, table.profile or {}
    ent = ml.resolve_column(table, entity, ("dimension", "id", "text")) if entity else ml._pick_entity(table, df)
    meas = ml.resolve_column(table, measure, ("measure",)) or prof.get("primary_measure")
    date = ml._date_col(table, date_col)
    if not (ent and meas and date):
        return {"error": "Needs a customer/account column, an amount and a date to predict customer behaviour."}
    d = df.dropna(subset=[ent, date, meas])
    ref = d[date].max()
    span = (ref - d[date].min()).days
    horizon = int(min(horizon_days, max(14, span // 4)))
    if span < 2 * horizon + 30:
        return {"error": f"Only {span} days of history — need about {2 * horizon + 30} to learn what happens next."}
    disc = next((m for m in prof.get("measures", []) if DISCOUNT.search(m) and m != meas), None)
    noun = ml.entity_noun(ent)

    cut = ref - pd.Timedelta(days=horizon)
    X = _entity_features(d, ent, date, meas, cut, disc, horizon)
    future = d[(d[date] > cut) & (d[date] <= ref)].groupby(ent)[meas].agg(["size", "sum"])
    y_quiet = (future["size"].reindex(X.index, fill_value=0) == 0).astype(int)
    y_value = future["sum"].reindex(X.index, fill_value=0.0)
    now = _entity_features(d, ent, date, meas, ref, disc, horizon)
    if len(X) < 25:
        return {"error": f"Only {len(X)} {noun} — too few to learn from."}

    out = {"table": table.name, "entity": ent, "entity_noun": noun, "measure": meas, "horizon_days": horizon,
           "as_of": f"{ref:%d %b %Y}", "customers": len(now), "findings": [], "models": []}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        # expected spend in the next window: a model competes with simple run-rate baselines on the backtest
        reg = {"Gradient boosting": HistGradientBoostingRegressor(max_iter=100, learning_rate=0.1, random_state=RNG),
               "Linear (ridge)": make_pipeline(StandardScaler(), RidgeCV(alphas=np.logspace(-2, 3, 12)))}
        cv = KFold(3, shuffle=True, random_state=RNG)
        yv = np.log1p(y_value.clip(lower=0))
        cand = {k: np.expm1(cross_val_predict(m, X, yv, cv=cv)).clip(min=0) for k, m in reg.items()}
        cand["Usual 12-month pace"] = X["usual_window_value"].values
        cand["Last-period run-rate"] = X["value_last_window"].values
        cand["Blend of pace and run-rate"] = 0.5 * X["usual_window_value"].values + 0.5 * X["value_last_window"].values
        mae = {k: float(np.mean(np.abs(v - y_value.values))) for k, v in cand.items()}
        best_r = min(mae, key=mae.get)
        naive = float(np.mean(np.abs(y_value.values - y_value.mean())))
        skill = 1 - mae[best_r] / naive if naive else 0.0
        agg_err = abs(cand[best_r].sum() - y_value.sum()) / max(y_value.sum(), 1)
        if best_r in reg:
            mr = reg[best_r].fit(X, yv)
            exp_value = pd.Series(np.expm1(mr.predict(now[X.columns])).clip(min=0), index=now.index)
        elif best_r == "Usual 12-month pace":
            exp_value = now["usual_window_value"]
        elif best_r == "Last-period run-rate":
            exp_value = now["value_last_window"]
        else:
            exp_value = 0.5 * now["usual_window_value"] + 0.5 * now["value_last_window"]
        single = noun[:-1] if noun.endswith("s") else noun
        out["models"].append({"purpose": f"Next {horizon} days spend per {single}", "name": best_r,
                              "metric": "skill vs average (backtest)", "score": round(skill, 3),
                              "quality": "strong" if skill > .4 else "useful" if skill > .15 else "weak",
                              "backtest_total_error_pct": round(float(agg_err) * 100, 1),
                              "candidates": {k: round(v, 2) for k, v in sorted(mae.items(), key=lambda kv: kv[1])}})
        # chance of going quiet (no purchase in the next window)
        rate = float(y_quiet.mean())
        out["quiet_rate_history_pct"] = round(rate * 100, 1)
        p_quiet = None
        if 0.03 <= rate <= 0.97 and y_quiet.sum() >= 8 and (1 - y_quiet).sum() >= 8:
            clf = {"Gradient boosting": HistGradientBoostingClassifier(max_iter=100, learning_rate=0.1, random_state=RNG,
                                                                       class_weight="balanced"),
                   "Logistic regression": make_pipeline(StandardScaler(), LogisticRegression(max_iter=800, class_weight="balanced"))}
            scv = StratifiedKFold(3, shuffle=True, random_state=RNG)
            auc = {k: float(np.mean(cross_val_score(m, X, y_quiet, cv=scv, scoring="roc_auc"))) for k, m in clf.items()}
            best_c = max(auc, key=auc.get)
            mc = clf[best_c].fit(X, y_quiet)
            p_quiet = pd.Series(mc.predict_proba(now[X.columns])[:, 1], index=now.index)
            out["models"].append({"purpose": f"Chance a {noun[:-1] if noun.endswith('s') else noun} goes quiet", "name": best_c,
                                  "metric": "ROC AUC", "score": round(auc[best_c], 3),
                                  "quality": "strong" if auc[best_c] > .8 else "useful" if auc[best_c] > .65 else "weak"})

    recent = now["value_last_window"]
    change = exp_value - recent
    expected_total, recent_total = float(exp_value.sum()), float(recent.sum())
    out["expected_value_next"] = round(expected_total, 2)
    out["value_last_window"] = round(recent_total, 2)
    out["expected_change_pct"] = round((expected_total - recent_total) / recent_total * 100, 1) if recent_total else None
    risk = pd.DataFrame({"expected_value": exp_value, "last_window_value": recent, "change": change,
                         "usual": now["usual_window_value"], "recency_days": now["recency_days"], "orders": now["orders"]})
    if p_quiet is not None:
        risk["p_quiet"] = p_quiet
        risk["value_at_risk"] = p_quiet * risk["last_window_value"].clip(lower=0)
        at_risk = risk[risk["p_quiet"] >= 0.5]
        out["at_risk_count"] = int(len(at_risk))
        out["value_at_risk"] = round(float(risk["value_at_risk"].sum()), 2)
        top = risk.sort_values("value_at_risk", ascending=False).head(10)
    else:   # repeat buying is near-universal: flag customers running well below their usual pace
        slow = risk[(risk["usual"] > 0) & (risk["last_window_value"] < 0.6 * risk["usual"])]
        slow = slow.assign(gap=slow["usual"] - slow["last_window_value"])
        out["at_risk_count"] = int(len(slow))
        out["value_at_risk"] = round(float(slow["gap"].sum()), 2)
        top = slow.sort_values("gap", ascending=False).head(10)
        out["compare_label"] = f"usual {horizon}-day pace"
    usual_mode = p_quiet is None
    out.setdefault("compare_label", f"expected next {horizon} days")
    out["top_at_risk"] = [{"name": str(i), "expected_value": round(float(r.expected_value), 2),
                           "last_window_value": round(float(r.last_window_value), 2),
                           "compare_value": round(float(r.usual if usual_mode else r.expected_value), 2),
                           "change_pct": (round(float((r.last_window_value - r.usual) / r.usual * 100), 1) if usual_mode and r.usual
                                          else round(float(r.change / r.last_window_value * 100), 1) if r.last_window_value else None),
                           "p_quiet": None if "p_quiet" not in r else round(float(r.p_quiet), 3),
                           "recency_days": int(r.recency_days)} for i, r in top.iterrows()]
    growing = risk[risk["last_window_value"] > 0].sort_values("change", ascending=False).head(5)
    out["top_growing"] = [{"name": str(i), "expected_value": round(float(r.expected_value), 2),
                           "change_pct": round(float(r.change / r.last_window_value * 100), 1)} for i, r in growing.iterrows()]

    h = f"next {horizon} days"
    out["findings"].append(f"Existing {noun} are expected to bring {fmt(expected_total)} in {meas.replace('_', ' ')} over the {h}"
                           + (f" ({out['expected_change_pct']:+.1f}% vs the last {horizon} days)." if out["expected_change_pct"] is not None else "."))
    if p_quiet is not None:
        out["findings"].append(f"{out['at_risk_count']} {noun} are more likely than not to go quiet; they put "
                               f"{fmt(out['value_at_risk'])} of recent {meas.replace('_', ' ')} at risk.")
    else:
        out["findings"].append(f"Nearly all {noun} bought again within {horizon} days in the past, so instead of churn the model flags "
                               f"slowing accounts: {out['at_risk_count']} {noun} spent at least 40% below their usual pace in the last "
                               f"{horizon} days, a gap of {fmt(out['value_at_risk'])}.")
    if out["top_at_risk"]:
        names = ", ".join(x["name"] for x in out["top_at_risk"][:3])
        out["findings"].append(f"Contact first: {names}.")
    out["charts"] = [{"type": "hbar", "title": f"{noun.capitalize()} most at risk (recent {meas.replace('_', ' ')})",
                      "labels": [x["name"] for x in out["top_at_risk"][:8]],
                      "series": [{"name": f"Last {horizon} days", "data": [x["last_window_value"] for x in out["top_at_risk"][:8]]},
                                 {"name": out["compare_label"].capitalize(), "data": [x["compare_value"] for x in out["top_at_risk"][:8]]}],
                      "format": "number"}]
    out["model"] = out["models"][-1]
    return out


# ------------------------------------------------------------------ 3. what-if scenarios
_WHATIF_MODELS: dict = {}


def _whatif_model(table, target: str):
    from sklearn.ensemble import HistGradientBoostingRegressor
    key = tkey(table) + (target,)
    if key in _WHATIF_MODELS:
        return _WHATIF_MODELS[key]
    df = ml._sample(table.df.dropna(subset=[target]), 4000)
    num, cat = ml._features(table, target, df, max_card=40)
    X = ml._design(df, num, cat, None)
    for c in cat:
        X[c] = X[c].astype("category")
    m = HistGradientBoostingRegressor(max_iter=120, learning_rate=0.1, categorical_features="from_dtype", random_state=RNG)
    from sklearn.model_selection import train_test_split
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        Xa, Xb, ya, yb = train_test_split(X, df[target], test_size=0.25, random_state=RNG)
        r2 = float(m.fit(Xa, ya).score(Xb, yb))      # held-out R²
        m.fit(X, df[target])
    val = (m, X, num, r2, len(table.df) / len(df))
    while len(_WHATIF_MODELS) >= 24:                   # trained models are large; keep the recent ones
        _WHATIF_MODELS.pop(next(iter(_WHATIF_MODELS)), None)
    _WHATIF_MODELS[key] = val
    return val


def whatif_options(table) -> dict:
    prof = table.profile or {}
    target = profit_col(table) or prof.get("primary_measure")
    if not target:
        return {"error": "No measure to simulate."}
    levers = [m for m in prof.get("measures", []) if m != target]
    return {"table": table.name, "target": target, "targets": prof.get("measures", []), "levers": levers}


def what_if(table, target: str | None, lever: str, change_pct: float) -> dict:
    """Change `lever` by change_pct % (percent-like columns move by points instead) and predict `target`."""
    prof = table.profile or {}
    target = ml.resolve_column(table, target, ("measure",)) or profit_col(table) or prof.get("primary_measure")
    lever = ml.resolve_column(table, lever, ("measure",))
    if not target or not lever or lever == target:
        return {"error": "Pick a measure to change that is different from the outcome."}
    m, X, num, r2, scale = _whatif_model(table, target)
    if lever not in X.columns:
        return {"error": f"'{lever}' is too closely tied to '{target}' to simulate separately."}
    from .common import is_pct_col
    pts = is_pct_col(lever, table.df[lever])
    X2 = X.copy()
    if pts:
        X2[lever] = (X2[lever] + change_pct / 100).clip(lower=0, upper=1)
        how = f"{change_pct:+.0f} points"
    else:
        X2[lever] = X2[lever] * (1 + change_pct / 100)
        how = f"{change_pct:+.0f}%"
    base, scen = float(m.predict(X).sum() * scale), float(m.predict(X2).sum() * scale)
    actual = float(table.df[target].sum())
    delta = scen - base
    pct = delta / abs(base) * 100 if base else None
    quality = "strong" if r2 > .6 else "useful" if r2 > .3 else "weak"
    finding = (f"If {lever.replace('_', ' ')} changes by {how}, {target.replace('_', ' ')} is predicted to move by "
               f"{'+' if delta >= 0 else ''}{fmt(delta)}" + (f" ({pct:+.1f}%)" if pct is not None else "") + " over the same history.")
    return {"table": table.name, "target": target, "lever": lever, "change": change_pct, "change_label": how,
            "baseline": round(base, 2), "scenario": round(scen, 2), "actual": round(actual, 2), "delta": round(delta, 2),
            "delta_pct": None if pct is None else round(pct, 1), "findings": [finding,
            "This is what the pattern in your data implies, not a guarantee: customers may react differently to a new policy."],
            "model": {"name": "Gradient boosting", "metric": "R²", "score": round(r2, 3), "quality": quality}}


# ------------------------------------------------------------------ 4. growth breakdown
def growth_breakdown(table, measure: str | None = None, date_col: str | None = None, dim: str | None = None) -> dict:
    df, prof = table.df, table.profile or {}
    meas = ml.resolve_column(table, measure, ("measure",)) or prof.get("primary_measure")
    date = ml._date_col(table, date_col)
    if not (meas and date):
        return {"error": "Needs a measure and a date."}
    d = df.dropna(subset=[date])
    s = time_series(d, date, meas, "sum", "M")
    from .common import last_period_partial
    if last_period_partial(d, date, "M", s):
        s = s.iloc[:-1]
    if len(s) < 2:
        return {"error": "Needs at least two complete months."}
    cur_p, prev_p = s.index[-1], s.index[-2]
    yoy_p = cur_p - pd.DateOffset(years=1)
    comps = [("previous month", prev_p)] + ([("same month last year", yoy_p)] if yoy_p in s.index else [])
    month = d[date].dt.to_period("M").dt.to_timestamp()
    dims = [c for c in prof.get("dimensions", []) if 2 <= d[c].nunique() <= 12]
    dim = ml.resolve_column(table, dim, ("dimension",)) if dim else (dims[0] if dims else None)
    out = {"table": table.name, "measure": meas, "period": period_label(cur_p, "M"), "comparisons": [], "findings": [], "charts": []}
    for label, p in comps:
        a, b = d[month == p], d[month == cur_p]
        va, vb, na, nb = a[meas].sum(), b[meas].sum(), len(a), len(b)
        if not na or not nb:
            continue
        aa, ab = va / na, vb / nb
        vol = (nb - na) * aa
        val = (ab - aa) * nb
        comp = {"vs": label, "period_vs": period_label(p, "M"), "before": round(float(va), 2), "after": round(float(vb), 2),
                "change": round(float(vb - va), 2), "change_pct": round(float((vb - va) / va * 100), 1) if va else None,
                "orders_before": int(na), "orders_after": int(nb), "avg_before": round(float(aa), 2), "avg_after": round(float(ab), 2),
                "volume_effect": round(float(vol), 2), "value_effect": round(float(val), 2)}
        if dim:
            g = pd.DataFrame({"before": a.groupby(dim)[meas].sum(), "after": b.groupby(dim)[meas].sum()}).fillna(0)
            g["change"] = g["after"] - g["before"]
            g = g.sort_values("change")
            comp["by"] = dim
            comp["movers"] = [{"name": str(k), "change": round(float(v), 2)} for k, v in g["change"].items()]
        out["comparisons"].append(comp)
        mv = comp.get("movers") or []
        lead = max(mv, key=lambda x: abs(x["change"])) if mv else None
        out["findings"].append(
            f"{period_label(cur_p, 'M')} vs {label}: {meas.replace('_', ' ')} {'up' if vb >= va else 'down'} {fmt(abs(vb - va))}"
            + (f" ({comp['change_pct']:+.1f}%)" if comp["change_pct"] is not None else "")
            + f". {'More' if vol >= 0 else 'Fewer'} orders account for {'+' if vol >= 0 else ''}{fmt(vol)}; "
              f"{'bigger' if val >= 0 else 'smaller'} orders for {'+' if val >= 0 else ''}{fmt(val)}"
            + (f". Biggest mover: {lead['name']} ({'+' if lead['change'] >= 0 else ''}{fmt(lead['change'])})." if lead else "."))
    if out["comparisons"]:
        c = out["comparisons"][0]
        out["charts"].append({"type": "waterfall", "title": f"What changed {meas.replace('_', ' ')} vs {c['vs']}",
                              "labels": [c["period_vs"], "Number of orders", "Value per order", c and out["period"]],
                              "series": [{"name": meas, "data": [c["before"], c["volume_effect"], c["value_effect"], c["after"]]}],
                              "format": "number"})
    out["model"] = {"name": "Volume × value decomposition", "detail": "change = Δorders × old average + Δaverage × new orders"}
    return out


# ------------------------------------------------------------------ 5. profit leaks
def profit_leaks(table) -> dict:
    df, prof = table.df, table.profile or {}
    pc = profit_col(table)
    if not pc:
        return {"error": "No profit or margin column to look for losses."}
    dims = [c for c in prof.get("dimensions", []) if 2 <= df[c].nunique() <= 30][:6]
    total = float(df[pc].sum())
    losing_rows = df[df[pc] < 0]
    out = {"table": table.name, "profit": pc, "total_profit": round(total, 2),
           "loss_from_losing_records": round(float(losing_rows[pc].sum()), 2),
           "losing_share_pct": round(len(losing_rows) / max(len(df), 1) * 100, 1), "segments": [], "findings": [], "charts": []}
    combos = []
    for k in (1, 2):
        for cols in combinations(dims, k):
            g = df.groupby(list(cols))[pc].agg(["sum", "size"])
            g = g[(g["sum"] < 0) & (g["size"] >= max(15, len(df) * 0.002))]
            for key, r in g.iterrows():
                key = key if isinstance(key, tuple) else (key,)
                combos.append({"segment": " · ".join(f"{c.replace('_', ' ')}: {v}" for c, v in zip(cols, key)),
                               "loss": round(float(r["sum"]), 2), "records": int(r["size"]), "depth": k})
    combos.sort(key=lambda x: x["loss"])
    seen, segs = set(), []
    for c in combos:   # the same loss at two levels of detail (Chairs / Furniture · Chairs) is listed once
        k = (c["loss"], c["records"])
        if k in seen:
            continue
        segs.append(c)
        seen.add(k)
        if len(segs) >= 8:
            break
    out["segments"] = segs
    disc = next((m for m in prof.get("measures", []) if DISCOUNT.search(m)), None)
    if disc and df[disc].nunique() > 3:
        from .common import is_pct_col
        pct = is_pct_col(disc, df[disc])
        bands = pd.cut(df[disc], bins=[-0.001, 0, .1, .2, .3, .5, 1.01] if pct else 5)
        b = df.groupby(bands, observed=True)[pc].agg(["sum", "mean", "size"])
        lab = (lambda iv: "no discount" if iv.right <= 0 else f"{max(iv.left, 0) * 100:.0f}–{iv.right * 100:.0f}%") if pct else str
        out["by_discount"] = [{"band": lab(iv), "profit": round(float(r["sum"]), 2), "avg_profit": round(float(r["mean"]), 2),
                               "records": int(r["size"])} for iv, r in b.iterrows()]
        neg = [x for x in out["by_discount"] if x["avg_profit"] < 0]
        if neg:
            out["findings"].append(f"Orders with {neg[0]['band']} discount lose money on average ({fmt(neg[0]['avg_profit'])} per order); "
                                   f"together, discount bands with negative profit cost {fmt(-sum(x['profit'] for x in neg))}.")
        out["charts"].append({"type": "bar", "title": f"{pc.replace('_', ' ').title()} by {disc.replace('_', ' ')} band",
                              "labels": [x["band"] for x in out["by_discount"]],
                              "series": [{"name": pc, "data": [x["profit"] for x in out["by_discount"]]}], "format": "number"})
    out["findings"].insert(0, f"{out['losing_share_pct']:.0f}% of records lose money, costing {fmt(-out['loss_from_losing_records'])} "
                              f"against {fmt(total)} total {pc.replace('_', ' ')}.")
    if segs:
        out["findings"].append("Biggest loss-making segments: " + "; ".join(f"{s['segment']} ({fmt(s['loss'])})" for s in segs[:3]) + ".")
    out["model"] = {"name": "Segment scan", "detail": f"every 1- and 2-way combination of {len(dims)} dimensions"}
    return out
