"""Out-of-sample forecast benchmark: old engine vs new engine.

For several random seeds, simulate sales up to Jan 2027, give each engine only the data up to
31 Oct 2026, and score its Nov-Jan forecast against what actually happened.
Series: total revenue, revenue per region, units per product (9 series x N seeds).

    python scripts/benchmark_forecast.py [n_seeds]
"""
from __future__ import annotations

import sys
import warnings
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app import forecasting as F                     # noqa: E402
from app.semantic import Metric                      # noqa: E402
from generate_sample_data import generate            # noqa: E402

CUTOFF = pd.Timestamp("2026-10-31")
H = 3


def old_forecast(s: pd.Series, h: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The previous engine's logic, copied as it was (raw monthly totals, one model, sqrt(h) 95% bands)."""
    try:
        from statsmodels.tsa.holtwinters import ExponentialSmoothing
        seasonal = "add" if len(s) >= 24 else None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model = ExponentialSmoothing(s.values, trend="add", damped_trend=True, seasonal=seasonal,
                                         seasonal_periods=12 if seasonal else None).fit()
        fc = model.forecast(h)
        resid_sd = float(np.std(model.resid))
        if not seasonal and len(s) >= 15:
            v = s.values
            lag_corr = np.corrcoef(v[12:], v[:-12])[0, 1] if len(v) - 12 >= 3 else 0
            if lag_corr > 0.5:
                ratio = v[-3:].sum() / v[-15:-12].sum() if v[-15:-12].sum() else 1.0
                fc = np.array([v[-12 + k] * ratio for k in range(h)])
                resid_sd = float(np.std(v[12:] - v[:-12] * ratio))
    except Exception:
        x = np.arange(len(s))
        res = stats.linregress(x, s.values)
        fc = res.intercept + res.slope * np.arange(len(s), len(s) + h)
        resid_sd = float(np.std(s.values - (res.intercept + res.slope * x)))
    fc = np.clip(np.asarray(fc, dtype=float), 0, None)
    lo = np.array([v - 1.96 * resid_sd * np.sqrt(i + 1) for i, v in enumerate(fc)])
    hi = np.array([v + 1.96 * resid_sd * np.sqrt(i + 1) for i, v in enumerate(fc)])
    return fc, lo, hi


def series_list(df: pd.DataFrame):
    rev, units = Metric("revenue", "revenue"), Metric("units", "units")
    yield "total revenue", df, rev
    for r in sorted(df.region.unique()):
        yield f"revenue {r}", df[df.region == r], rev
    for p in sorted(df["product"].unique()):
        yield f"units {p}", df[df["product"] == p], units


def run_seed(seed: int) -> list[dict]:
    df = generate(seed=seed, end="2027-01-31")
    df["_date"] = pd.to_datetime(df["order_date"])
    out = []
    for name, sub, m in series_list(df):
        hist, fut = sub[sub["_date"] <= CUTOFF], sub[sub["_date"] > CUTOFF]
        actual = fut.groupby(fut["_date"].dt.to_period("M"))[m.column].sum().values[:H]
        raw_m = hist.groupby(hist["_date"].dt.to_period("M"))[m.column].sum().astype(float)
        o_fc, o_lo, o_hi = old_forecast(raw_m, H)
        daily = F.daily_series(hist, m)
        clean, _ = F.clean_daily(daily)
        res = F.forecast(F.monthly_from_daily(clean, m).values, H)
        for eng, fc, lo, hi in (("old", o_fc, o_lo, o_hi), ("new", res.values, res.low, res.high)):
            out.append({"seed": seed, "series": name, "engine": eng,
                        "abs_err": float(np.abs(fc - actual).sum()), "actual": float(actual.sum()),
                        "covered": int(((actual >= lo) & (actual <= hi)).sum()), "n": len(actual),
                        "width": float((hi - lo).sum() / actual.sum()),
                        "method": res.method if eng == "new" else "old"})
    return out


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    with ProcessPoolExecutor(2) as ex:
        rows = [r for rs in ex.map(run_seed, range(1, n + 1)) for r in rs]
    df = pd.DataFrame(rows)
    g = df.groupby(["series", "engine"]).agg(abs_err=("abs_err", "sum"), actual=("actual", "sum"))
    wape = (g.abs_err / g.actual * 100).unstack("engine")[["old", "new"]].round(1)
    print(f"Forecast error (WAPE %, Nov 2026 - Jan 2027, {n} simulated datasets) — lower is better\n")
    print(wape.to_string())
    tot = df.groupby("engine").agg(abs_err=("abs_err", "sum"), actual=("actual", "sum"),
                                   covered=("covered", "sum"), n=("n", "sum"), width=("width", "mean"))
    print("\nOverall WAPE %:      old {:.1f}   new {:.1f}".format(
        tot.loc["old", "abs_err"] / tot.loc["old", "actual"] * 100, tot.loc["new", "abs_err"] / tot.loc["new", "actual"] * 100))
    print("Range coverage:      old {:.0%} (claims 95%)   new {:.0%} (claims 80%)".format(
        tot.loc["old", "covered"] / tot.loc["old", "n"], tot.loc["new", "covered"] / tot.loc["new", "n"]))
    print("Avg range width:     old {:.0%} of actual   new {:.0%} of actual".format(
        tot.loc["old", "width"] / H, tot.loc["new", "width"] / H))
    print("\nModels chosen by the new engine:")
    print(df[df.engine == "new"].method.value_counts().to_string())


if __name__ == "__main__":
    main()
