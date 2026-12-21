"""Predictions: forecasts, customer outlook, what-if, growth breakdown, profit leaks (on the demo data)."""
import os
import tempfile
import time

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        for _ in range(60):
            cs = c.get("/api/connections").json()["connections"]
            if cs and all(x["status"].get("state") == "ready" for x in cs):
                break
            time.sleep(0.25)
        yield c


def test_forecasts_cover_metrics(client):
    fc = client.get("/api/predict/forecasts").json()["forecasts"]
    names = {f["name"] for f in fc}
    assert {"Sales", "Profit"} <= names
    f = next(x for x in fc if x["name"] == "Sales")
    assert len(f["forecast"]) == 3 and f["next"]["low"] <= f["next"]["value"] <= f["next"]["high"]
    assert f["quality"] and f["chart"]["series"]


def test_customer_outlook(client):
    r = client.get("/api/predict/customers").json()
    assert not r.get("error") and r["entity"] == "customer_name" and r["customers"] > 100
    assert r["expected_value_next"] > 0 and r["top_at_risk"] and r["models"][0]["backtest_total_error_pct"] < 40
    assert all(x["last_window_value"] < x["compare_value"] for x in r["top_at_risk"])   # slowing vs usual pace


def test_whatif_discount_cut_raises_profit(client):
    o = client.get("/api/predict/whatif").json()
    assert o["target"] == "profit" and "discount" in o["levers"]
    r = client.post("/api/predict/whatif", json={"lever": "discount", "change": -5}).json()
    assert r["delta"] > 0 and r["change_label"] == "-5 points" and r["model"]["score"] > 0.3
    bad = client.post("/api/predict/whatif", json={"lever": "profit", "change": 5}).json()
    assert bad.get("error")


def test_growth_breakdown_adds_up(client):
    r = client.get("/api/predict/growth").json()
    c = r["comparisons"][0]
    assert abs(c["volume_effect"] + c["value_effect"] - c["change"]) < 1
    assert r["charts"][0]["type"] == "waterfall"


def test_profit_leaks(client):
    r = client.get("/api/predict/leaks").json()
    assert r["loss_from_losing_records"] < 0 and r["segments"] and all(s["loss"] < 0 for s in r["segments"])
    assert len({(s["loss"], s["records"]) for s in r["segments"]}) == len(r["segments"])
    assert r["by_discount"]
