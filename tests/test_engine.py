"""Tests on synthetic data with patterns planted on purpose (see scripts/generate_sample_data.py).

    python scripts/generate_sample_data.py && pytest -q
"""
from datetime import date

import pytest

from app.core import get_app
from app.timeparse import parse_period

REF = date(2026, 10, 31)


@pytest.fixture(scope="module")
def app():
    return get_app()


def types(r):
    return [i["type"] for i in r["insights"]]


# ---------- time phrases
@pytest.mark.parametrize("text,start,end", [
    ("last quarter", date(2026, 7, 1), date(2026, 9, 30)),
    ("Q2 2026", date(2026, 4, 1), date(2026, 6, 30)),
    ("last month", date(2026, 9, 1), date(2026, 9, 30)),
    ("in 2025", date(2025, 1, 1), date(2025, 12, 31)),
    ("last 30 days", date(2026, 10, 2), date(2026, 10, 31)),
    ("this year vs last year", date(2026, 1, 1), date(2026, 10, 31)),
])
def test_periods(text, start, end):
    p = parse_period(text, REF)
    assert (p.start, p.end) == (start, end)


def test_yoy_comparison():
    p = parse_period("this year vs last year", REF)
    assert p.prev_start == date(2025, 1, 1) and p.prev_end == date(2025, 10, 31)


# ---------- question understanding
def test_parse_filters_and_metric(app):
    plan = app.questions.parse("Why did units fall for cold brew in East last quarter?")
    assert plan.intent == "why"
    assert plan.metric == "units"
    assert plan.filters == {"region": ["East"], "product": ["Cold Brew"]}


def test_parse_top_n(app):
    plan = app.questions.parse("bottom 3 products by revenue")
    assert plan.intent == "top_n" and plan.top_n == 3 and plan.ascending and plan.group_by == "product"


def test_synonyms(app):
    assert app.questions.parse("turnover by zone").metric == "revenue"
    assert app.questions.parse("turnover by zone").group_by == "region"


# ---------- planted patterns are found
def test_finds_east_drop(app):
    r = app.ask("How did sales do in East last quarter?")
    change = next(i for i in r["insights"] if i["type"] == "change")
    assert change["evidence"]["pct_change"] < -20


def test_finds_east_as_counter_driver(app):
    r = app.ask("Why did revenue change last quarter?")
    drivers = next(i for i in r["insights"] if i["type"] == "drivers")
    assert "East" in drivers["headline"]


def test_finds_spike(app):
    r = app.ask("Any unusual spikes in sales?")
    assert r["insights"][0]["type"] == "anomaly"
    assert r["insights"][0]["evidence"]["anomalies"][0]["date"] == "09 Sep 2026"


def test_finds_upward_trend(app):
    r = app.ask("revenue trend over the last 12 months")
    t = r["insights"][0]
    assert t["type"] == "trend" and t["evidence"]["pct_per_month"] > 1


def test_finds_seasonality(app):
    r = app.ask("Cold brew sales last quarter")
    assert "seasonal" in r["insights"][0]["headline"]


def test_finds_customer_concentration(app):
    r = app.ask("top 5 customers by revenue this year")
    assert r["insights"][0]["evidence"]["ranking"][0]["name"] == "CUST-001"
    assert r["insights"][0]["evidence"]["top3_share"] > 0.3


def test_forecast_positive(app):
    r = app.ask("forecast cold brew units for the next 3 months")
    f = r["insights"][0]
    assert f["type"] == "forecast" and all(v >= 0 for v in f["evidence"]["forecast"])


def test_target_uses_second_source(app):
    r = app.ask("Are we on track against target last quarter?")
    assert r["insights"][0]["type"] == "target"


def test_unclear_question_gets_suggestions(app):
    r = app.ask("hmm")
    assert r.get("suggestions")


def test_run_metric(app):
    r = app.run_metric("revenue", group_by="region", period="Q3 2026")
    assert len(r["rows"]) == 4 and r["rows"][0]["value"] > 0
