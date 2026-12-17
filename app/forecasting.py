"""Forecasting toolkit: cleaning, model tournament, backtesting, nowcasting. No LLM.

Why this exists
---------------
A single fixed model gives a number but no evidence that the number is any good.
This module makes every forecast earn its place:

  1. clean      - one-off spikes (a bulk order, a data error) are found at the daily level
                  and replaced by a typical day, so they do not bend the trend or the forecast.
  2. tournament - several simple, well-understood models compete
                  (naive, drift, moving average, seasonal naive, seasonal naive x growth,
                  SES, damped Holt, Theta, Holt-Winters, robust log-linear trend).
  3. backtest   - each model forecasts the last few months from data before them
                  (rolling origin). The one with the lowest error wins; if a blend of
                  the best few is better still, the blend wins.
  4. intervals  - ranges come from the errors the winner actually made in the backtest,
                  per horizon, so they are honest about how wrong it tends to be.
  5. nowcast    - a month in progress is projected from what is booked so far plus a
                  typical day for each remaining weekday.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy import stats

from .semantic import Metric

Z80 = 1.2816   # 80% two-sided interval: the usual "likely range" in business forecasting
SEASON = 12


# ------------------------------------------------------------------ cleaning
@dataclass
class Outlier:
    date: pd.Timestamp
    value: float
    typical: float

    @property
    def excess(self) -> float:
        return self.value - self.typical


def daily_series(df: pd.DataFrame, m: Metric) -> pd.Series:
    if not len(df):
        return pd.Series(dtype=float)
    s = df.groupby(df["_date"].dt.normalize())[m.column].agg(m.agg).astype(float)
    idx = pd.date_range(s.index.min(), s.index.max(), freq="D")
    return s.reindex(idx, fill_value=0.0 if m.additive else np.nan)


def clean_daily(daily: pd.Series, z_cut: float = 6.0) -> tuple[pd.Series, list[Outlier]]:
    """Replace one-off extreme days by a typical value for that weekday.

    Typical = median of the same weekday over the surrounding +-4 weeks, so growth and
    weekday patterns are respected. The cut-off is deliberately strict (z > 6): only
    days that are clearly not part of normal business are touched.
    """
    s = daily.dropna()
    if len(s) < 28:
        return daily, []
    typical = pd.Series(index=s.index, dtype=float)
    for wd in range(7):
        sub = s[s.index.weekday == wd]
        typical.loc[sub.index] = sub.rolling(9, center=True, min_periods=3).median().values
    typical = typical.where(typical > 0)
    ratio = (s / typical).dropna()
    if len(ratio) < 28:
        return daily, []
    med = ratio.median()
    mad = (ratio - med).abs().median()
    if not mad:
        return daily, []
    z = 0.6745 * (ratio - med) / mad
    out: list[Outlier] = []
    cleaned = daily.copy()
    for d in z[z.abs() > z_cut].index:
        # only treat big days as one-offs, and only if the next week did not stay at that level
        nxt = ratio.loc[d + pd.Timedelta(days=1): d + pd.Timedelta(days=7)]
        if len(nxt) and abs(float(nxt.median()) - med) > 3 * mad / 0.6745:
            continue  # looks like a level shift, not a one-off
        out.append(Outlier(d, float(s.loc[d]), float(typical.loc[d])))
        cleaned.loc[d] = float(typical.loc[d])
    out.sort(key=lambda o: abs(o.excess), reverse=True)
    return cleaned, out


def monthly_from_daily(daily: pd.Series, m: Metric) -> pd.Series:
    if not len(daily):
        return pd.Series(dtype=float)
    s = daily.groupby(daily.index.to_period("M")).agg("sum" if m.additive else "mean")
    return s.astype(float)


def hampel_monthly(s: pd.Series, z_cut: float = 4.0) -> tuple[pd.Series, list[str]]:
    """For averages (not splittable by day): pull extreme months back to a local median."""
    if len(s) < 7:
        return s, []
    med = s.rolling(5, center=True, min_periods=3).median()
    resid = s - med
    mad = (resid - resid.median()).abs().median()
    if not mad:
        return s, []
    z = 0.6745 * resid / mad
    hit = z.abs() > z_cut
    return s.where(~hit, med), [p.strftime("%b %Y") for p in s.index[hit]]


# ------------------------------------------------------------------ seasonality / trend
def seasonal_strength(y: np.ndarray) -> float:
    """Correlation between each month and the same month a year earlier, after removing trend.

    ~0 = no yearly pattern, >0.5 = strong yearly pattern. Needs at least 6 overlapping pairs.
    """
    n = len(y)
    if n < SEASON + 6:
        return 0.0
    x = np.arange(n)
    pos = (y > 0).all()
    yy = np.log(y) if pos else y
    slope, icpt = theil_sen(x, yy)
    r = yy - (icpt + slope * x)
    a, b = r[SEASON:], r[:-SEASON]
    if np.std(a) == 0 or np.std(b) == 0:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def seasonal_amplitude(y: np.ndarray) -> float:
    """Typical size of the yearly swing, as a fraction of the level (0.1 = +-10%)."""
    n = len(y)
    if n < SEASON + 6:
        return 0.0
    x = np.arange(n)
    pos = (y > 0).all()
    yy = np.log(y) if pos else y / (np.mean(np.abs(y)) or 1.0)
    slope, icpt = theil_sen(x, yy)
    return float(np.std(yy - (icpt + slope * x)))


def theil_sen(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    res = stats.theilslopes(y, x)
    return float(res[0]), float(res[1])


@dataclass
class TrendResult:
    pct_per_month: float          # compound growth if positive data, else slope / mean
    slope: float                  # units per month
    p_value: float                # Mann-Kendall (Kendall tau vs time)
    r_squared: float
    fitted: np.ndarray
    seasonal: float
    deseasonalised: bool
    yoy_pct: float | None         # last 12 months vs the 12 before (or the overlap available)


def robust_trend(y: np.ndarray, seasonal_hint: float | None = None) -> TrendResult:
    """Outlier-resistant trend: Theil-Sen slope + Mann-Kendall test.

    If the series has a strong yearly pattern and enough history, the trend is measured on
    year-over-year differences so that summer peaks are not mistaken for growth.
    """
    n = len(y)
    x = np.arange(n, dtype=float)
    seas = seasonal_strength(y) if seasonal_hint is None else seasonal_hint
    pos = bool((y > 0).all())
    deseas = False
    work = np.log(y) if pos else y.astype(float)
    if seas > 0.5 and n >= SEASON + 4:
        # remove the yearly shape: average deviation of each calendar slot from its local level
        level = pd.Series(work).rolling(SEASON, center=True, min_periods=SEASON // 2).mean().values
        dev = work - level
        slot = np.array([np.nanmean(dev[i::SEASON]) for i in range(SEASON)])
        slot -= np.nanmean(slot)
        work = work - slot[np.arange(n) % SEASON]
        deseas = True
    slope, icpt = theil_sen(x, work)
    tau = stats.kendalltau(x, work)
    fit_work = icpt + slope * x
    resid = work - fit_work
    ss_tot = float(np.sum((work - work.mean()) ** 2)) or 1.0
    r2 = max(0.0, 1 - float(np.sum(resid ** 2)) / ss_tot)
    if pos:
        pct = (np.exp(slope) - 1) * 100
        fitted = np.exp(icpt + slope * x)
        if deseas:
            fitted = fitted * np.exp(slot[np.arange(n) % SEASON])
        unit_slope = float(np.mean(y)) * (np.exp(slope) - 1)
    else:
        mean = float(np.mean(np.abs(y))) or 1.0
        pct = slope / mean * 100
        fitted = icpt + slope * x
        unit_slope = slope
    yoy = None
    if n >= SEASON + 3:
        k = min(SEASON, n - SEASON)
        last, before = y[-k:].sum(), y[-k - SEASON:n - SEASON].sum()
        if before:
            yoy = float((last - before) / abs(before) * 100)
    return TrendResult(float(pct), float(unit_slope), float(tau.pvalue if not np.isnan(tau.pvalue) else 1.0),
                       float(r2), np.asarray(fitted, dtype=float), float(seas), deseas, yoy)


# ------------------------------------------------------------------ models
def _quiet(fn):
    def wrap(y, h):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return np.asarray(fn(np.asarray(y, dtype=float), h), dtype=float)
    return wrap


@_quiet
def m_naive(y, h):
    return np.repeat(y[-1], h)


@_quiet
def m_drift(y, h):
    slope = (y[-1] - y[0]) / max(len(y) - 1, 1)
    return y[-1] + slope * np.arange(1, h + 1)


@_quiet
def m_mean3(y, h):
    return np.repeat(y[-3:].mean(), h)


@_quiet
def m_snaive(y, h):
    return np.array([y[len(y) - SEASON + (i % SEASON)] for i in range(h)])


@_quiet
def m_snaive_growth(y, h):
    """Same month last year x growth of the last 3 months vs the same 3 months a year earlier."""
    base = y[-SEASON - 3:-SEASON].sum()
    ratio = y[-3:].sum() / base if base else 1.0
    ratio = float(np.clip(ratio, 0.5, 2.0))
    return m_snaive(y, h) * ratio


@_quiet
def m_ses(y, h):
    from statsmodels.tsa.holtwinters import SimpleExpSmoothing
    return SimpleExpSmoothing(y, initialization_method="estimated").fit().forecast(h)


@_quiet
def m_holt_damped(y, h):
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    return ExponentialSmoothing(y, trend="add", damped_trend=True,
                                initialization_method="estimated").fit().forecast(h)


@_quiet
def m_theta(y, h):
    from statsmodels.tsa.forecasting.theta import ThetaModel
    return ThetaModel(y, period=1, deseasonalize=False).fit().forecast(h)


@_quiet
def m_loglinear(y, h):
    x = np.arange(len(y), dtype=float)
    if (y > 0).all():
        s, i = theil_sen(x, np.log(y))
        return np.exp(i + s * np.arange(len(y), len(y) + h))
    s, i = theil_sen(x, y)
    return i + s * np.arange(len(y), len(y) + h)


@_quiet
def m_hw_add(y, h):
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    return ExponentialSmoothing(y, trend="add", damped_trend=True, seasonal="add", seasonal_periods=SEASON,
                                initialization_method="estimated").fit().forecast(h)


@_quiet
def m_hw_mul(y, h):
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    return ExponentialSmoothing(y, trend="add", damped_trend=True, seasonal="mul", seasonal_periods=SEASON,
                                initialization_method="estimated").fit().forecast(h)


# name -> (function, minimum history, needs yearly pattern, readable name)
MODELS: dict[str, tuple] = {
    "naive":         (m_naive, 2, False, "last value"),
    "drift":         (m_drift, 4, False, "straight-line drift"),
    "mean3":         (m_mean3, 3, False, "3-month average"),
    "ses":           (m_ses, 4, False, "exponential smoothing"),
    "holt_damped":   (m_holt_damped, 6, False, "damped-trend smoothing"),
    "theta":         (m_theta, 6, False, "Theta method"),
    "loglinear":     (m_loglinear, 6, False, "robust growth trend"),
    "snaive":        (m_snaive, SEASON + 1, True, "same month last year"),
    "snaive_growth": (m_snaive_growth, SEASON + 3, True, "same month last year x recent growth"),
    "hw_add":        (m_hw_add, 2 * SEASON + 2, True, "Holt-Winters (additive seasonality)"),
    "hw_mul":        (m_hw_mul, 2 * SEASON + 2, True, "Holt-Winters (multiplicative seasonality)"),
}


# ------------------------------------------------------------------ tournament
@dataclass
class ForecastResult:
    values: np.ndarray
    low: np.ndarray
    high: np.ndarray
    method: str
    method_key: str
    wape: float | None                       # backtest weighted abs % error (0.08 = 8%)
    bias: float | None                       # backtest mean signed error % (+ = over-forecasts)
    backtests: int
    leaderboard: list[dict] = field(default_factory=list)
    seasonal: float = 0.0
    interval: str = "80%"

    @property
    def accuracy_label(self) -> str:
        if self.wape is None:
            return "not enough history to test"
        w = self.wape * 100
        if w < 5:
            return "high"
        if w < 12:
            return "good"
        if w < 25:
            return "moderate"
        return "low"


def _candidates(n: int, seas: float, min_train: int, nonneg: bool) -> list[str]:
    out = []
    for k, (_, need, needs_season, _) in MODELS.items():
        if min_train < need:
            continue
        if needs_season and seas < 0.3:
            continue  # do not let a seasonal model win by luck when there is no yearly pattern
        if k == "hw_mul" and not nonneg:
            continue
        out.append(k)
    return out


def _safe(fc: np.ndarray, nonneg: bool) -> np.ndarray | None:
    if fc is None or not np.all(np.isfinite(fc)):
        return None
    return np.clip(fc, 0, None) if nonneg else fc


def forecast(y: np.ndarray, h: int, nonneg: bool = True, max_backtests: int = 10,
             blend_margin: float = 0.15, blend_size: int = 3) -> ForecastResult:
    """Pick the most accurate model on recent history and forecast h steps ahead.

    Defaults were chosen with scripts/benchmark_forecast.py (true out-of-sample test on simulated
    data): up to 10 backtest months, and the blend of the 3 best models is preferred unless a single
    model is more than 15% better - small backtest wins are mostly luck, blends generalise better.
    """
    y = np.asarray(y, dtype=float)
    n = len(y)
    seas = seasonal_strength(y)
    n_bt = int(min(max_backtests, max(0, n - 6)))
    min_train = n - n_bt
    names = _candidates(n, seas, n - 3, nonneg) if n_bt >= 3 else []

    errors: dict[str, list[list[float]]] = {}       # model -> per-horizon list of signed relative errors
    abs_err: dict[str, float] = {}
    abs_act: dict[str, float] = {}
    signed: dict[str, float] = {}
    preds: dict[str, dict[int, np.ndarray]] = {}

    def score(origins: list[int], get) -> tuple[list[list[float]], float, float, float]:
        errs = [[] for _ in range(h)]
        e_all, a_all = [], []
        for o in origins:
            fc = get(o)
            act = y[o:o + len(fc)]
            for i in range(len(fc)):
                errs[i].append((fc[i] - act[i]) / (abs(act[i]) or 1.0))
            e_all.append(fc - act)
            a_all.append(act)
        e, a = np.concatenate(e_all), np.concatenate(a_all)
        return errs, float(np.abs(e).sum()), float(np.abs(a).sum()) or 1.0, float(e.sum())

    for k in names:
        fn, need = MODELS[k][0], MODELS[k][1]
        origins = [o for o in range(min_train, n) if o >= need]   # a model joins once it has enough history
        if len(origins) < 3:
            continue
        preds[k] = {}
        for o in origins:
            try:
                fc = _safe(fn(y[:o], min(h, n - o)), nonneg)
            except Exception:
                fc = None
            if fc is None:
                preds.pop(k)
                break
            preds[k][o] = fc
        if k not in preds:
            continue
        errors[k], abs_err[k], abs_act[k], signed[k] = score(origins, lambda o, k=k: preds[k][o])

    board = sorted(((abs_err[k] / abs_act[k], k) for k in errors), key=lambda t: t[0])

    # blend of the best few: usually steadier than any single model
    blend_members: list[str] = []
    if len(board) >= blend_size:
        top = [k for _, k in board[:blend_size]]
        common = sorted(set.intersection(*(set(preds[k]) for k in top)))
        if len(common) >= 3:
            blend_members = top
            k = "blend"
            errors[k], abs_err[k], abs_act[k], signed[k] = score(
                common, lambda o: np.mean([preds[t][o] for t in top], axis=0))
            board.append((abs_err[k] / abs_act[k], k))
            board.sort(key=lambda t: t[0])

    if board:
        wape, best = board[0]
        bl = next(((w, k) for w, k in board if k == "blend"), None)
        if bl and best != "blend" and bl[0] <= wape * (1 + blend_margin):
            wape, best = bl
    else:  # too little history to test: fall back to a sensible default
        best = "holt_damped" if n >= 6 else ("drift" if n >= 4 else "naive")
        wape = None

    def run(k: str) -> np.ndarray:
        if k == "blend":
            return np.mean([MODELS[m][0](y, h) for m in blend_members], axis=0)
        return MODELS[k][0](y, h)

    try:
        fc = _safe(run(best), nonneg)
    except Exception:
        fc = None
    if fc is None:
        best, wape = "naive", None
        fc = _safe(m_naive(y, h), nonneg)

    # intervals from backtest errors, per horizon (relative, so they scale with the level)
    if best in errors and any(len(e) for e in errors[best]):
        rel_sd = []
        for i in range(h):
            e = np.array(errors[best][i]) if i < len(errors[best]) else np.array([])
            if len(e) >= 3:
                rel_sd.append(float(np.sqrt(np.mean(e ** 2))))
            else:
                base = rel_sd[0] if rel_sd else float(np.sqrt(np.mean(np.array(errors[best][0]) ** 2)))
                rel_sd.append(base * np.sqrt(i + 1))
        rel_sd = np.maximum.accumulate(np.array(rel_sd))   # uncertainty never shrinks further out
    else:
        x = np.arange(n)
        s, i0 = theil_sen(x, y)
        resid = y - (i0 + s * x)
        rel = float(np.std(resid) / (np.mean(np.abs(y)) or 1.0))
        rel_sd = rel * np.sqrt(np.arange(1, h + 1))
    half = Z80 * rel_sd * np.abs(fc)
    low, high = fc - half, fc + half
    if nonneg:
        low = np.clip(low, 0, None)

    if best == "blend":
        label_ = "blend of " + ", ".join(MODELS[m][3] for m in blend_members)
    else:
        label_ = MODELS[best][3]
    bias = (signed[best] / abs_act[best]) if best in signed else None
    leaderboard = [{"model": ("blend" if k == "blend" else MODELS[k][3]), "key": k, "wape_pct": round(w * 100, 2)}
                   for w, k in board[:6]]
    return ForecastResult(fc, low, high, label_, best, wape, bias, n_bt if board else 0, leaderboard, seas)


# ------------------------------------------------------------------ nowcast (month in progress)
@dataclass
class Nowcast:
    month: pd.Period
    booked: float
    projected: float
    low: float
    high: float
    days_done: int
    days_total: int


def weekday_profile(daily: pd.Series, weeks: int = 8) -> pd.Series:
    """Typical value per weekday over the last few weeks (Mon=0..Sun=6)."""
    recent = daily.dropna()
    recent = recent[recent.index > recent.index.max() - pd.Timedelta(weeks=weeks)]
    prof = recent.groupby(recent.index.weekday).median()
    return prof.reindex(range(7)).fillna(prof.mean() if len(prof) else 0.0)


def nowcast_month(daily_clean: pd.Series, daily_raw: pd.Series, m: Metric) -> Nowcast | None:
    """If the data stops part-way through a month, project where that month will land."""
    if not len(daily_raw) or not m.additive:
        return None
    last = daily_raw.index.max()
    month = last.to_period("M")
    end = month.end_time.normalize()
    if last >= end:
        return None
    start = month.start_time
    booked = float(daily_raw[daily_raw.index >= start].sum())
    prof = weekday_profile(daily_clean)
    rest = pd.date_range(last + pd.Timedelta(days=1), end, freq="D")
    remaining = float(sum(prof.loc[d.weekday()] for d in rest))
    # daily noise -> uncertainty of the remaining days
    recent = daily_clean[daily_clean.index > last - pd.Timedelta(weeks=8)].dropna()
    typ = recent.index.map(lambda d: prof.loc[d.weekday()])
    resid = (recent.values - np.asarray(typ, dtype=float))
    sd = float(np.std(resid)) * np.sqrt(len(rest)) if len(resid) > 7 else 0.15 * remaining
    proj = booked + remaining
    return Nowcast(month, booked, proj, max(booked, proj - Z80 * sd), proj + Z80 * sd,
                   int((last - start).days + 1), int(month.days_in_month))


def weekday_weighted_share(daily_clean: pd.Series, start, end, covered_end) -> float:
    """Share of a period's expected total that falls between start and covered_end.

    Used to pro-rate a monthly target fairly: if weekends are quiet, the first 15 days
    of a month hold more than 15/30 of the month's business when they contain more weekdays.
    """
    days = pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq="D")
    if not len(days):
        return 1.0
    prof = weekday_profile(daily_clean, weeks=12) if len(daily_clean) else pd.Series(1.0, index=range(7))
    if prof.sum() <= 0:
        prof = pd.Series(1.0, index=range(7))
    w = np.array([prof.loc[d.weekday()] for d in days], dtype=float)
    cov = days <= pd.Timestamp(covered_end)
    tot = w.sum()
    return float(w[cov].sum() / tot) if tot else float(cov.mean())
