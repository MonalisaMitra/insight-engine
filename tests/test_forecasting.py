"""Tests for the forecasting / accuracy upgrades (spike cleaning, backtested model choice, nowcast)."""
import numpy as np
import pandas as pd
import pytest

from app import forecasting as F
from app.core import get_app
from app.semantic import Metric

REV = Metric("revenue", "revenue")


@pytest.fixture(scope="module")
def app():
    return get_app()


@pytest.fixture(scope="module")
def sales(app):
    ds = app.store.datasets["sales"]
    return app.store.rows(ds, None, None, {})


# ---------- cleaning
def test_one_off_day_is_found_and_removed(sales):
    daily = F.daily_series(sales, REV)
    clean, outs = F.clean_daily(daily)
    assert outs and outs[0].date == pd.Timestamp("2026-09-09")
    assert outs[0].excess > 1_000_000
    assert clean.loc["2026-09-09"] < daily.loc["2026-09-09"] / 5


def test_level_shift_is_not_treated_as_spike():
    idx = pd.date_range("2026-01-01", periods=120, freq="D")
    y = pd.Series(100.0, index=idx) + np.random.default_rng(0).normal(0, 3, 120)
    y[idx >= "2026-03-15"] *= 3          # permanent jump, not a one-off
    _, outs = F.clean_daily(y)
    assert len(outs) <= 1


# ---------- model tournament
def test_seasonal_series_picks_seasonal_model():
    t = np.arange(36)
    y = 1000 * 1.01 ** t * (1 + 0.6 * np.sin(2 * np.pi * t / 12)) + np.random.default_rng(1).normal(0, 20, 36)
    r = F.forecast(y, 3)
    assert r.seasonal > 0.5
    assert "same month" in r.method or "Holt-Winters" in r.method
    truth = 1000 * 1.01 ** np.arange(36, 39) * (1 + 0.6 * np.sin(2 * np.pi * np.arange(36, 39) / 12))
    assert np.abs(r.values - truth).sum() / truth.sum() < 0.08


def test_growth_series_beats_flat_forecast():
    t = np.arange(24)
    y = 500 * 1.03 ** t + np.random.default_rng(2).normal(0, 5, 24)
    r = F.forecast(y, 3)
    assert r.values[-1] > y[-1]          # keeps growing, does not flat-line
    assert r.wape is not None and r.wape < 0.05


def test_intervals_widen_with_horizon():
    y = 100 + np.cumsum(np.random.default_rng(3).normal(1, 4, 24))
    r = F.forecast(y, 4)
    width = r.high - r.low
    assert all(width[i] <= width[i + 1] + 1e-9 for i in range(3))
    assert (r.low <= r.values).all() and (r.values <= r.high).all()


def test_short_history_still_forecasts():
    r = F.forecast(np.array([10, 12, 11, 13, 12, 14.0]), 2)
    assert len(r.values) == 2 and np.isfinite(r.values).all()


# ---------- nowcast and weekday-weighted pro-rating
def test_nowcast_mid_month_lands_near_actual(sales):
    full_oct = sales[(sales["_date"] >= "2026-10-01")]["revenue"].sum()
    part = sales[sales["_date"] <= "2026-10-15"]
    raw = F.daily_series(part, REV)
    clean, _ = F.clean_daily(raw)
    nc = F.nowcast_month(clean, raw, REV)
    assert nc and nc.days_done == 15 and nc.days_total == 31
    assert abs(nc.projected - full_oct) / full_oct < 0.08
    assert nc.low <= nc.projected <= nc.high


def test_weekday_weighting_differs_from_calendar_days(sales):
    clean, _ = F.clean_daily(F.daily_series(sales, REV))
    # 1-2 Nov 2026 is a weekend: less than 2/30 of November's normal business
    share = F.weekday_weighted_share(clean, "2026-11-01", "2026-11-30", "2026-11-02")
    assert share < 2 / 30


# ---------- end-to-end answers
def test_forecast_not_inflated_by_spike(app):
    r = app.ask("forecast revenue for the next 3 months")
    f = r["insights"][0]
    assert f["type"] == "forecast"
    assert f["evidence"]["forecast"][0] < 38e5              # old engine said ₹40.4L because of the spike
    assert f["evidence"]["backtest_wape_pct"] is not None
    assert any(d["date"] == "09 Sep 2026" for d in f["evidence"]["excluded_days"])


def test_seasonal_forecast_compares_with_last_year(app):
    f = app.ask("forecast cold brew units for the next 3 months")["insights"][0]
    assert "same 3 months last year" in f["headline"]


def test_change_reports_underlying_move(app):
    r = app.ask("How did sales do last month?")
    ch = next(i for i in r["insights"] if i["type"] == "change")
    assert ch["evidence"]["pct_change"] > 40
    assert abs(ch["evidence"]["underlying_pct_change"]) < 5
    assert "normal" in ch["headline"]


def test_target_flags_spike(app):
    r = app.ask("Are we on track against target in September 2026?")
    t = r["insights"][0]
    assert t["type"] == "target" and t["evidence"]["underlying_gap_pct"] < t["evidence"]["gap_pct"]


def test_trend_answer_comes_first(app):
    r = app.ask("revenue trend over the last 12 months")
    assert r["insights"][0]["type"] == "trend"
    assert r["insights"][0]["evidence"]["yoy_pct"] > 10
