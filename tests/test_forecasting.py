"""Forecast / trend accuracy: spike cleaning, seasonal events kept, backtested model choice, nowcast, Pulse."""
import io
import os
import tempfile
import time

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.analytics import forecasting as F  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_app import ask, upload, wizard  # noqa: E402


def daily_sales(end="2025-10-31", spike="2025-09-09", seed=7):
    """Two years of daily orders: 2%/month growth, quieter weekends, one bulk order on `spike`."""
    rng = np.random.default_rng(seed)
    days = pd.date_range("2024-01-01", end, freq="D")
    rows = []
    for d in days:
        lam = 40 * 1.02 ** ((d.year - 2024) * 12 + d.month - 1) * (1.15 if d.weekday() < 5 else 0.8)
        for region in ("East", "West"):
            rows.append((d, region, float(rng.poisson(lam) * 100)))
    df = pd.DataFrame(rows, columns=["order_date", "region", "revenue"])
    if spike:
        df.loc[len(df)] = (pd.Timestamp(spike), "West", 500_000.0)
    return df


# ---------------------------------------------------------------- module
def test_one_off_spike_removed():
    df = daily_sales()
    s = df.groupby("order_date").revenue.sum().asfreq("D", fill_value=0.0)
    clean, outs = F.clean_daily(s)
    assert outs and outs[0].date == pd.Timestamp("2025-09-09") and outs[0].excess > 400_000


def test_recurring_yearly_spike_is_kept():
    idx = pd.date_range("2023-01-01", "2025-12-31", freq="D")
    s = pd.Series(1000.0, index=idx) + np.random.default_rng(1).normal(0, 50, len(idx))
    for bf in ("2023-11-24", "2024-11-29", "2025-11-28"):   # Black Friday every year
        s[bf] *= 5
    _, outs = F.clean_daily(s)
    assert not outs


def test_seasonal_series_uses_seasonal_model():
    t = np.arange(36)
    y = 1000 * 1.01 ** t * (1 + 0.6 * np.sin(2 * np.pi * t / 12)) + np.random.default_rng(1).normal(0, 20, 36)
    r = F.forecast(y, 3, "M")
    assert r.seasonal_used
    truth = 1000 * 1.01 ** np.arange(36, 39) * (1 + 0.6 * np.sin(2 * np.pi * np.arange(36, 39) / 12))
    assert np.abs(r.values - truth).sum() / truth.sum() < 0.08


def test_growth_series_keeps_growing():
    y = 500 * 1.03 ** np.arange(24) + np.random.default_rng(2).normal(0, 5, 24)
    r = F.forecast(y, 3, "M")
    assert r.values[-1] > y[-1] and r.wape < 0.05


def test_ranges_widen_and_contain_forecast():
    y = 100 + np.cumsum(np.random.default_rng(3).normal(1, 4, 30))
    r = F.forecast(y, 4, "M")
    w = r.high - r.low
    assert all(w[i] <= w[i + 1] + 1e-9 for i in range(3))
    assert (r.low <= r.values).all() and (r.values <= r.high).all()


def test_nowcast_lands_near_full_month():
    df = daily_sales(end="2025-10-31")
    full = df[df.order_date >= "2025-10-01"].revenue.sum()
    part = df[df.order_date <= "2025-10-12"]
    raw = part.groupby("order_date").revenue.sum().asfreq("D", fill_value=0.0)
    clean, _ = F.clean_daily(raw)
    nc = F.nowcast(clean, raw, pd.Timestamp("2025-10-01"), pd.Timestamp("2025-10-31"))
    assert nc.days_done == 12 and nc.days_total == 31
    assert abs(nc.projected - full) / full < 0.06 and nc.low <= nc.projected <= nc.high


# ---------------------------------------------------------------- end to end
@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        for _ in range(60):
            cs = c.get("/api/connections").json()["connections"]
            if cs and all(x["status"].get("state") == "ready" for x in cs):
                break
            time.sleep(0.25)
        for name, end in (("spiky_sales", "2025-10-31"), ("mtd_sales", "2025-10-14")):
            buf = io.BytesIO(daily_sales(end=end).to_csv(index=False).encode())
            wizard(c, "csv", name, upload_id=upload(c, [(f"{name}.csv", buf, "text/csv")]))
        yield c


def test_forecast_excludes_spike_and_reports_backtest(client):
    r = ask(client, "forecast revenue for next 3 months", sid="fc1", table="spiky_sales")
    text = " ".join(r["insights"]).replace("**", "")
    assert "09 Sep 2025" in text and "Tested on the last" in text
    acc = next(k for k in r["kpis"] if k["label"] == "Backtest accuracy")
    assert acc["value"] != "–"
    nov = float(r["table"]["rows"][0][1] if isinstance(r["table"]["rows"][0], list) else list(r["table"]["rows"][0].values())[1])
    oct_actual = daily_sales()[lambda d: (d.order_date >= "2025-10-01")].revenue.sum()
    assert nov < oct_actual * 1.1          # not pulled up by the 5 lakh bulk order


def test_trend_mentions_spike_and_is_robust(client):
    r = ask(client, "monthly revenue trend", sid="tr1", table="spiky_sales")
    assert "trending up" in r["headline"]
    assert any("one-off day on 09 Sep 2025" in i.replace("**", "") for i in r["insights"])
    assert any("{{good:up about 2.0% a month}}" in i for i in r["insights"])   # the growth planted in the data


def test_pulse_underlying_change_and_pace(client):
    p = ask(client, "how is revenue doing?", sid="pl1", table="spiky_sales").get("pulse")
    if p:
        pop = next(c for c in p["cards"] if c["type"] == "pop")
        assert "underlying change" in pop["text"]
        assert not any(c["type"] == "unusual" and "below" in c["text"] for c in p["cards"])
    p2 = ask(client, "how is revenue doing?", sid="pl2", table="mtd_sales").get("pulse")
    if p2:
        assert any(c["type"] == "pace" for c in p2["cards"])
