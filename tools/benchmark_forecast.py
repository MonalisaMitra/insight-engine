"""Forecast holdout benchmark on the demo data: previous forecaster vs the current one.

Cuts each series (all orders, per region, per category; sales, quantity, order count) at several points,
forecasts the next periods from the data before the cut, and scores against what actually happened.

    python tools/benchmark_forecast.py
"""
import sys, os, tempfile, sqlite3, warnings
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
warnings.filterwarnings("ignore")
import numpy as np, pandas as pd
from app.demo_data import build_demo_db
from app.analytics import forecasting as F
from sklearn.linear_model import Ridge
from app.analytics.common import time_series

# the previous forecaster, kept here for comparison
def old(s: pd.Series, grain: str, h: int):
    """Small model-selection loop: naive, linear trend, trend + seasonality (Ridge). Picks lowest backtest MAE."""
    y = s.values.astype(float)
    n = len(y)
    period = {"M": 12, "Q": 4, "W": 52, "D": 7, "Y": 1}[grain]

    def feats(idx_ts, t):
        X = [t, t ** 2 / max(n, 1)]
        cols = np.column_stack(X)
        if period > 1 and n >= 2 * period:
            key = {"M": idx_ts.month, "Q": idx_ts.quarter, "W": idx_ts.isocalendar().week.values.astype(int) % 52,
                   "D": idx_ts.dayofweek}[grain]
            dummies = np.eye(period)[np.asarray(key) % period]
            cols = np.column_stack([cols, dummies])
        return cols

    def fit_predict(kind, y_tr, idx_tr, idx_fut):
        t_tr = np.arange(len(y_tr), dtype=float)
        t_fu = np.arange(len(y_tr), len(y_tr) + len(idx_fut), dtype=float)
        if kind == "naive":
            k = min(3, len(y_tr))
            return np.repeat(y_tr[-k:].mean(), len(idx_fut))
        if kind == "trend":
            c = np.polyfit(t_tr, y_tr, 1)
            return np.polyval(c, t_fu)
        Xtr, Xfu = feats(idx_tr, t_tr), feats(idx_fut, t_fu)
        if Xtr.shape[1] != Xfu.shape[1]:
            return np.polyval(np.polyfit(t_tr, y_tr, 1), t_fu)
        return Ridge(alpha=1.0).fit(Xtr, y_tr).predict(Xfu)

    kinds = ["naive", "trend"] + (["seasonal"] if period > 1 and n >= 2 * period else [])
    test = max(2, min(h, n // 4))
    scores = {}
    for k in kinds:
        if n - test < 3:
            scores[k] = np.inf
            continue
        p = fit_predict(k, y[:-test], s.index[:-test], s.index[-test:])
        scores[k] = float(np.mean(np.abs(p - y[-test:])))
    best = min(scores, key=scores.get)
    freq = {"M": "MS", "Q": "QS", "W": "W-MON", "D": "D", "Y": "YS"}[grain]
    fut_idx = pd.date_range(s.index[-1], periods=h + 1, freq=freq)[1:]
    pred = fit_predict(best, y, s.index, fut_idx)
    in_p = fit_predict(best, y[:-test], s.index[:-test], s.index[-test:]) if n - test >= 3 else y[-test:]
    resid_sd = float(np.std(y[-test:] - in_p)) or float(np.std(y)) * 0.1
    if (y >= 0).all():
        pred = np.clip(pred, 0, None)
    mape = float(np.mean(np.abs((y[-test:] - in_p) / np.where(y[-test:] == 0, np.nan, y[-test:])))) if n - test >= 3 else None
    return fut_idx, pred, resid_sd, best, mape


db = build_demo_db(os.path.join(tempfile.mkdtemp(), 'd.db'))
d = pd.read_sql("select * from orders", sqlite3.connect(db), parse_dates=['order_date'])
d = d[d.order_date < '2025-11-01']  # complete months only
import json
KW = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
rows = []
subsets = [("all", d)] + [(f"region={r}", d[d.region == r]) for r in d.region.unique()] + [(f"cat={c}", d[d.category == c]) for c in d.category.unique()]
for g, h, cuts in [("M", 3, [3, 6, 9, 12]), ("Q", 2, [2, 4]), ("W", 8, [8, 20, 32, 44])]:
    for name, sub in subsets:
        for meas, agg in [("sales", "sum"), ("quantity", "sum"), (None, "count")]:
            s = time_series(sub, 'order_date', meas, agg, g).astype(float).fillna(0)
            if g == "W":
                s = s.iloc[1:-1]
            if g == "Q":
                s = s.iloc[:-1]   # 2025 Q4 holds only October
            for cut in cuts:
                tr, te = s.iloc[:-cut], s.iloc[-cut:].iloc[:h]
                if len(tr) < 8:
                    continue
                _, po, sd, _, _ = old(tr, g, h)
                cl = F.clean_grain_series(sub[sub.order_date < tr.index[-1] + pd.offsets.MonthBegin(0) if g != "W" else sub.order_date < tr.index[-1] + pd.Timedelta(days=7)], 'order_date', meas, agg, g, tr)
                r = F.forecast(cl.series.values, h, g, **KW)
                band_old = 1.28 * sd * np.sqrt(np.arange(1, h + 1))
                for eng, p, lo, hi in (("old", po, po - band_old, po + band_old), ("new", r.values, r.low, r.high)):
                    rows.append(dict(grain=g, eng=eng, err=float(np.abs(p - te.values).sum()), act=float(te.values.sum()),
                                     hit=int(((te.values >= lo) & (te.values <= hi)).sum()), n=len(te)))
df = pd.DataFrame(rows)
for g, x in df.groupby("grain"):
    o, n = x[x.eng == "old"], x[x.eng == "new"]
    print(f"{g}: WAPE old {o.err.sum()/o.act.sum()*100:5.1f}%  new {n.err.sum()/n.act.sum()*100:5.1f}%   80% range coverage old {o.hit.sum()/o["n"].sum():.0%} new {n.hit.sum()/n["n"].sum():.0%}   ({len(o)} tests)")
o, n = df[df.eng == "old"], df[df.eng == "new"]
print(f"ALL: WAPE old {o.err.sum()/o.act.sum()*100:.1f}%  new {n.err.sum()/n.act.sum()*100:.1f}%  coverage old {o.hit.sum()/o["n"].sum():.0%} new {n.hit.sum()/n["n"].sum():.0%}")
