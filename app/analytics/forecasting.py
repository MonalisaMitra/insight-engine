"""Forecasting toolkit: spike cleaning, model tournament, backtesting, nowcasting, robust trend. No LLM.

Works at any grain the engine uses (D / W / M / Q / Y).

  1. clean      - one-off days (a bulk order, a data error) are found at the daily level and replaced by a
                  typical day, so they do not bend the trend or the forecast. Spikes that come back about a
                  year later (Black Friday, Diwali) are seasonal and are kept.
  2. tournament - simple, well-understood models compete: naive, drift, moving average, SES, damped Holt,
                  Theta, robust growth, seasonal naive, seasonal naive x growth, Holt-Winters add / mul.
  3. backtest   - each model forecasts the last few periods from data before them (rolling origin).
                  The most accurate wins; a blend of the best three wins when it is about as good
                  (small backtest wins are mostly luck, blends generalise better).
  4. ranges     - 80% ranges come from the errors the winner actually made in the backtest, per horizon.
  5. nowcast    - a period in progress is projected from what is booked so far plus a typical day for each
                  remaining weekday.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy import stats

Z80 = 1.2816
SEASON = {"D": 7, "W": 52, "M": 12, "Q": 4, "Y": 1}
RULE = {"D": "D", "W": "W-MON", "M": "MS", "Q": "QS", "Y": "YS"}
MAX_HISTORY = {"D": 730, "W": 260, "M": 120, "Q": 60, "Y": 40}


# ------------------------------------------------------------------ cleaning
@dataclass
class Outlier:
    date: pd.Timestamp
    value: float
    typical: float

    @property
    def excess(self) -> float:
        return self.value - self.typical


def native_daily(dates: pd.Series) -> bool:
    """True if the rows are dated by day (not monthly snapshots)."""
    u = pd.Series(pd.to_datetime(dates.dropna().unique())).sort_values()
    if len(u) < 28:
        return False
    return u.diff().median() <= pd.Timedelta(days=1)


def clean_daily(daily: pd.Series, z_cut: float = 6.0) -> tuple[pd.Series, list[Outlier]]:
    """Replace one-off extreme days by a typical value for that weekday.

    Typical = median of the same weekday over the surrounding +-4 weeks. Strict cut-off (z > 6), and a day is
    kept when the next week stayed at the new level (a level shift) or a similar spike happened about a year
    earlier or later (a seasonal event such as Black Friday).
    """
    s = daily.dropna().astype(float)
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
    flagged = z[z.abs() > z_cut]
    out: list[Outlier] = []
    cleaned = daily.copy()
    for d in flagged.index:
        nxt = ratio.loc[d + pd.Timedelta(days=1): d + pd.Timedelta(days=7)]
        if len(nxt) and abs(float(nxt.median()) - med) > 3 * mad / 0.6745:
            continue  # level shift, not a one-off
        recurring = False
        for yrs in (-1, 1):
            c = d + pd.DateOffset(years=yrs)
            near = z.loc[c - pd.Timedelta(days=7): c + pd.Timedelta(days=7)]
            if len(near) and (np.sign(near) == np.sign(z[d])).any() and near.abs().max() > z_cut / 2:
                recurring = True
        if recurring:
            continue  # seasonal event, keep it
        out.append(Outlier(d, float(s.loc[d]), float(typical.loc[d])))
        cleaned.loc[d] = float(typical.loc[d])
    out.sort(key=lambda o: abs(o.excess), reverse=True)
    return cleaned, out


# ------------------------------------------------------------------ seasonality / trend
def theil_sen(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    res = stats.theilslopes(y, x)
    return float(res[0]), float(res[1])


def _detrended(y: np.ndarray) -> np.ndarray:
    x = np.arange(len(y), dtype=float)
    yy = np.log(y) if (y > 0).all() else y / (np.mean(np.abs(y)) or 1.0)
    slope, icpt = theil_sen(x, yy)
    return yy - (icpt + slope * x)


def seasonal_strength(y: np.ndarray, period: int) -> float:
    """Correlation of each period with the same period one season earlier, after removing trend (needs 6 pairs)."""
    if period < 2 or len(y) < period + 6:
        return 0.0
    r = _detrended(np.asarray(y, dtype=float))
    a, b = r[period:], r[:-period]
    if np.std(a) == 0 or np.std(b) == 0:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def seasonal_amplitude(y: np.ndarray, period: int) -> float:
    """Typical size of the seasonal swing as a fraction of the level (0.1 = +-10%)."""
    if period < 2 or len(y) < period + 6:
        return 0.0
    return float(np.std(_detrended(np.asarray(y, dtype=float))))


@dataclass
class TrendResult:
    pct_per_period: float
    slope: float
    p_value: float
    r_squared: float
    fitted: np.ndarray
    deseasonalised: bool


def robust_trend(y: np.ndarray, period: int = 1, deseasonalise: bool = False) -> TrendResult:
    """Outlier-resistant trend: Theil-Sen slope (compound % per period on positive data) + Mann-Kendall test."""
    y = np.asarray(y, dtype=float)
    n = len(y)
    x = np.arange(n, dtype=float)
    pos = bool((y > 0).all())
    work = np.log(y) if pos else y.copy()
    slot = None
    if deseasonalise and period >= 2 and n >= period + 4:
        level = pd.Series(work).rolling(period, center=True, min_periods=max(2, period // 2)).mean().values
        dev = work - level
        slot = np.array([np.nanmean(dev[i::period]) if np.isfinite(dev[i::period]).any() else 0.0 for i in range(period)])
        slot = np.nan_to_num(slot - np.nanmean(slot))
        work = work - slot[np.arange(n) % period]
    slope, icpt = theil_sen(x, work)
    tau = stats.kendalltau(x, work)
    resid = work - (icpt + slope * x)
    ss_tot = float(np.sum((work - work.mean()) ** 2)) or 1.0
    r2 = max(0.0, 1 - float(np.sum(resid ** 2)) / ss_tot)
    if pos:
        pct = np.exp(slope) - 1
        fitted = np.exp(icpt + slope * x + (slot[np.arange(n) % period] if slot is not None else 0))
        unit = float(np.mean(y)) * pct
    else:
        pct = slope / (float(np.mean(np.abs(y))) or 1.0)
        fitted = icpt + slope * x + (slot[np.arange(n) % period] if slot is not None else 0)
        unit = slope
    p = float(tau.pvalue) if tau.pvalue is not None and np.isfinite(tau.pvalue) else 1.0
    return TrendResult(float(pct), float(unit), p, float(r2), np.asarray(fitted, dtype=float), slot is not None)


# ------------------------------------------------------------------ models  (y, h, period) -> forecast
def _quiet(fn):
    def wrap(y, h, p):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return np.asarray(fn(np.asarray(y, dtype=float), h, p), dtype=float)
    return wrap


@_quiet
def m_naive(y, h, p):
    return np.repeat(y[-1], h)


@_quiet
def m_drift(y, h, p):
    return y[-1] + (y[-1] - y[0]) / max(len(y) - 1, 1) * np.arange(1, h + 1)


@_quiet
def m_mean3(y, h, p):
    return np.repeat(y[-3:].mean(), h)


@_quiet
def m_snaive(y, h, p):
    return np.array([y[len(y) - p + (i % p)] for i in range(h)])


def _growth_k(p):
    return p if p <= 7 else 3


@_quiet
def m_snaive_growth(y, h, p):
    """Same period one season ago x growth of the latest periods vs the same periods one season earlier."""
    k = _growth_k(p)
    base = y[-p - k:-p].sum()
    ratio = float(np.clip(y[-k:].sum() / base, 0.5, 2.0)) if base else 1.0
    return np.array([y[len(y) - p + (i % p)] for i in range(h)]) * ratio


@_quiet
def m_season_avg(y, h, p):
    """Average of the same slot over the last 4 seasons, lifted to the latest season's level
    (for daily data: the typical value of that weekday over the last 4 weeks)."""
    k = 4
    slots = np.array([np.mean([y[len(y) - p * j + (i % p)] for j in range(1, k + 1)]) for i in range(p)])
    level = y[-p:].mean() / (y[-p * k:].mean() or 1.0)
    level = float(np.clip(level, 0.7, 1.4)) if p > 7 else 1.0
    return np.array([slots[i % p] for i in range(h)]) * level


@_quiet
def m_ses(y, h, p):
    from statsmodels.tsa.holtwinters import SimpleExpSmoothing
    return SimpleExpSmoothing(y, initialization_method="estimated").fit().forecast(h)


@_quiet
def m_holt_damped(y, h, p):
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    return ExponentialSmoothing(y, trend="add", damped_trend=True, initialization_method="estimated").fit().forecast(h)


@_quiet
def m_theta(y, h, p):
    from statsmodels.tsa.forecasting.theta import ThetaModel
    return ThetaModel(y, period=1, deseasonalize=False).fit().forecast(h)


@_quiet
def m_loglinear(y, h, p):
    x = np.arange(len(y), dtype=float)
    xf = np.arange(len(y), len(y) + h)
    if (y > 0).all():
        s, i = theil_sen(x, np.log(y))
        return np.exp(i + s * xf)
    s, i = theil_sen(x, y)
    return i + s * xf


@_quiet
def m_ridge_season(y, h, p):
    """Trend + one dummy per seasonal slot, ridge-regularised (the engine's original seasonal model)."""
    from sklearn.linear_model import Ridge
    n = len(y)
    t = np.arange(n + h, dtype=float)
    X = np.column_stack([t, t ** 2 / max(n, 1), np.eye(p)[np.arange(n + h) % p]])
    return Ridge(alpha=1.0).fit(X[:n], y).predict(X[n:])


@_quiet
def m_hw_add(y, h, p):
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    return ExponentialSmoothing(y, trend="add", damped_trend=True, seasonal="add", seasonal_periods=p,
                                initialization_method="estimated").fit().forecast(h)


@_quiet
def m_hw_mul(y, h, p):
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    return ExponentialSmoothing(y, trend="add", damped_trend=True, seasonal="mul", seasonal_periods=p,
                                initialization_method="estimated").fit().forecast(h)


# key -> (fn, min history as f(period), seasonal?, readable name)
MODELS: dict[str, tuple] = {
    "naive":         (m_naive, lambda p: 2, False, "last value"),
    "drift":         (m_drift, lambda p: 4, False, "straight-line drift"),
    "mean3":         (m_mean3, lambda p: 3, False, "3-period average"),
    "ses":           (m_ses, lambda p: 4, False, "exponential smoothing"),
    "holt_damped":   (m_holt_damped, lambda p: 6, False, "damped-trend smoothing"),
    "theta":         (m_theta, lambda p: 6, False, "Theta method"),
    "loglinear":     (m_loglinear, lambda p: 6, False, "robust growth trend"),
    "snaive":        (m_snaive, lambda p: p + 1, True, "same period last season"),
    "snaive_growth": (m_snaive_growth, lambda p: p + _growth_k(p), True, "same period last season x recent growth"),
    "season_avg":    (m_season_avg, lambda p: 4 * p if p >= 2 else 10 ** 9, False, "average of the same period over the last 4 seasons"),
    "ridge_season":  (m_ridge_season, lambda p: 2 * p, True, "trend + seasonal pattern (ridge regression)"),
    "hw_add":        (m_hw_add, lambda p: 2 * p + 2, True, "Holt-Winters (additive seasonality)"),
    "hw_mul":        (m_hw_mul, lambda p: 2 * p + 2, True, "Holt-Winters (multiplicative seasonality)"),
}
AVG_WORD = {"D": "average of the same weekday over the last 4 weeks", "W": "average of the same week over the last 4 years",
            "M": "average of the same month over the last 4 years", "Q": "average of the same quarter over the last 4 years"}
SEASON_WORD = {"D": "same weekday last week", "W": "same week last year", "M": "same month last year",
               "Q": "same quarter last year", "Y": "last year"}


def model_name(key: str, grain: str) -> str:
    name = MODELS[key][3]
    if key == "season_avg":
        return AVG_WORD.get(grain, name)
    return name.replace("same period last season", SEASON_WORD.get(grain, "same period last season"))


# ------------------------------------------------------------------ tournament
@dataclass
class ForecastResult:
    values: np.ndarray
    low: np.ndarray
    high: np.ndarray
    method: str
    method_key: str
    wape: float | None
    bias: float | None
    backtests: int
    leaderboard: list[dict] = field(default_factory=list)
    seasonal: float = 0.0
    seasonal_used: bool = False

    @property
    def accuracy_label(self) -> str:
        if self.wape is None:
            return "untested"
        w = self.wape * 100
        return "high" if w < 5 else "good" if w < 12 else "moderate" if w < 25 else "low"


def _safe(fc, nonneg):
    if fc is None or not np.all(np.isfinite(fc)):
        return None
    return np.clip(fc, 0, None) if nonneg else fc


def forecast(y: np.ndarray, h: int, grain: str = "M", nonneg: bool = True, max_backtests: int = 10,
             blend_margin: float = 0.15, blend_size: int = 3, season_gate: float = 0.1) -> ForecastResult:
    """Pick the most accurate model on recent history (or a blend of the best three) and forecast h steps."""
    y = np.asarray(y, dtype=float)[-MAX_HISTORY.get(grain, 240):]
    n = len(y)
    period = SEASON.get(grain, 1)
    seas = seasonal_strength(y, period)
    n_bt = int(min(max_backtests, max(0, n - 6)))
    min_train = n - n_bt
    bt_h = min(h, max(1, n_bt))
    names = []
    if n_bt >= 3:
        for k, (_, need, is_seas, _) in MODELS.items():
            if is_seas and (period < 2 or seas < season_gate):
                continue
            if k == "hw_mul" and not nonneg:
                continue
            if need(period) <= n - 3:
                names.append(k)

    errors, abs_err, abs_act, signed, preds = {}, {}, {}, {}, {}

    def score(origins, get):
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
        fn, need = MODELS[k][0], MODELS[k][1](period)
        origins = [o for o in range(min_train, n) if o >= need]
        if len(origins) < 3:
            continue
        preds[k] = {}
        for o in origins:
            try:
                fc = _safe(fn(y[:o], min(bt_h, n - o), period), nonneg)
            except Exception:
                fc = None
            if fc is None:
                preds.pop(k)
                break
            preds[k][o] = fc
        if k in preds:
            errors[k], abs_err[k], abs_act[k], signed[k] = score(origins, lambda o, k=k: preds[k][o])

    board = sorted(((abs_err[k] / abs_act[k], k) for k in errors), key=lambda t: t[0])
    members: list[str] = []
    if len(board) >= blend_size:
        top = [k for _, k in board[:blend_size]]
        common = sorted(set.intersection(*(set(preds[k]) for k in top)))
        if len(common) >= 3:
            members = top
            errors["blend"], abs_err["blend"], abs_act["blend"], signed["blend"] = score(
                common, lambda o: np.mean([preds[t][o] for t in top], axis=0))
            board.append((abs_err["blend"] / abs_act["blend"], "blend"))
            board.sort(key=lambda t: t[0])

    if board:
        wape, best = board[0]
        bl = next(((w, k) for w, k in board if k == "blend"), None)
        if bl and best != "blend" and bl[0] <= wape * (1 + blend_margin):
            wape, best = bl
    else:
        best, wape = ("holt_damped" if n >= 6 else "drift" if n >= 4 else "naive"), None

    def run(k):
        if k == "blend":
            return np.mean([MODELS[m][0](y, h, period) for m in members], axis=0)
        return MODELS[k][0](y, h, period)

    try:
        fc = _safe(run(best), nonneg)
    except Exception:
        fc = None
    if fc is None:
        best, wape = "naive", None
        fc = _safe(m_naive(y, h, period), nonneg)

    if best in errors and errors[best][0]:
        rel_sd, e0 = [], np.array(errors[best][0])
        base = float(np.sqrt(np.mean(e0 ** 2)))
        for i in range(h):
            e = np.array(errors[best][i]) if i < len(errors[best]) else np.array([])
            rel_sd.append(float(np.sqrt(np.mean(e ** 2))) if len(e) >= 3 else base * np.sqrt(i + 1))
        rel_sd = np.maximum.accumulate(np.array(rel_sd))
    else:
        x = np.arange(n)
        s_, i0 = theil_sen(x, y)
        rel = float(np.std(y - (i0 + s_ * x)) / (np.mean(np.abs(y)) or 1.0))
        rel_sd = rel * np.sqrt(np.arange(1, h + 1))
    half = Z80 * rel_sd * np.abs(fc)
    low, high = fc - half, fc + half
    if nonneg:
        low = np.clip(low, 0, None)

    used = [best] if best != "blend" else members
    label = ("blend of " + ", ".join(model_name(m, grain) for m in members)) if best == "blend" else model_name(best, grain)
    bias = signed[best] / abs_act[best] if best in signed else None
    lb = [{"model": "blend of the top 3" if k == "blend" else model_name(k, grain), "error_pct": round(w * 100, 1)}
          for w, k in board[:6]]
    return ForecastResult(fc, low, high, label, best, wape, bias, n_bt if board else 0, lb, seas,
                          any(MODELS[u][2] for u in used))


# ------------------------------------------------------------------ nowcast
@dataclass
class Nowcast:
    booked: float
    projected: float
    low: float
    high: float
    days_done: int
    days_total: int


def weekday_profile(daily: pd.Series, weeks: int = 8) -> pd.Series:
    d = daily.dropna()
    d = d[d.index > d.index.max() - pd.Timedelta(weeks=weeks)]
    prof = d.groupby(d.index.weekday).median()
    return prof.reindex(range(7)).fillna(prof.mean() if len(prof) else 0.0)


def nowcast(daily_clean: pd.Series, daily_raw: pd.Series, start: pd.Timestamp, end: pd.Timestamp) -> Nowcast | None:
    """Where will the period [start, end] land, given the days booked so far? Additive measures only."""
    if not len(daily_raw):
        return None
    last = daily_raw.index.max()
    start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    if last >= end or last < start:
        return None
    booked = float(daily_raw[(daily_raw.index >= start) & (daily_raw.index <= last)].sum())
    prof = weekday_profile(daily_clean)
    rest = pd.date_range(last + pd.Timedelta(days=1), end, freq="D")
    remaining = float(sum(prof.loc[d.weekday()] for d in rest))
    recent = daily_clean[daily_clean.index > last - pd.Timedelta(weeks=8)].dropna()
    resid = recent.values - np.array([prof.loc[d.weekday()] for d in recent.index], dtype=float)
    sd = float(np.std(resid)) * np.sqrt(len(rest)) if len(resid) > 7 else 0.15 * remaining
    proj = booked + remaining
    return Nowcast(booked, proj, max(booked, proj - Z80 * sd), proj + Z80 * sd,
                   int((last - start).days + 1), int((end - start).days + 1))


# ------------------------------------------------------------------ engine glue
@dataclass
class Cleaned:
    series: pd.Series                  # grain series with one-off days replaced by a typical day
    outliers: list
    daily_raw: pd.Series | None
    daily_clean: pd.Series | None


def clean_grain_series(df: pd.DataFrame, date_col: str, measure: str | None, agg: str, grain: str,
                       s: pd.Series) -> Cleaned:
    """Remove one-off days from a grain series `s` built by common.time_series (sum / count only)."""
    from .common import GRAIN_RULE, time_series
    if agg not in ("sum", "count") or not native_daily(df[date_col]):
        return Cleaned(s, [], None, None)
    raw = time_series(df, date_col, measure, agg, "D").astype(float).fillna(0.0)
    clean, outs = clean_daily(raw)
    if not outs:
        return Cleaned(s, [], raw, clean)
    excess = pd.Series({o.date: o.excess for o in outs}).sort_index()
    kw = {"label": "left", "closed": "left"} if grain == "W" else {}
    adj = excess.resample(GRAIN_RULE[grain], **kw).sum().reindex(s.index, fill_value=0.0) if grain != "D" \
        else excess.reindex(s.index, fill_value=0.0)
    return Cleaned(s - adj, outs, raw, clean)
