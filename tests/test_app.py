"""End-to-end tests: run with `pytest -q` from the project root."""
import io
import json
import sqlite3
import types

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.catalog import catalog


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def ask(c, q, sid="t", **kw):
    r = c.post("/api/ask", json={"question": q, "session_id": sid, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def orders():
    return catalog.get("orders").df


# ---------------------------------------------------------------- intent understanding
@pytest.mark.parametrize("q,intent", [
    ("hi", "help"),
    ("what data do you have", "list_tables"),
    ("what columns are in orders", "describe"),
    ("total sales", "aggregate"),
    ("sales by region", "breakdown"),
    ("top 5 customers by profit", "top_n"),
    ("which region has the highest profit", "top_n"),
    ("monthly sales trend", "trend"),
    ("compare west vs east", "compare"),
    ("2024 vs 2025 sales", "compare"),
    ("distribution of discount", "distribution"),
    ("does discount affect profit", "correlation"),
    ("any anomalies in sales", "anomaly"),
    ("forecast sales for next 6 months", "forecast"),
    ("show orders from Furniture with sales above 5000", "show_rows"),
    ("summarize the orders table", "overview"),
])
def test_intents(client, q, intent):
    assert ask(client, q, sid=q)["interpretation"]["intent"] == intent


# ---------------------------------------------------------------- numbers are right
def test_total_matches_pandas(client):
    r = ask(client, "total sales in 2024", sid="n1")
    d = orders()
    expected = d[d.order_date.dt.year == 2024].sales.sum()
    assert r["kpis"][0]["value"] == f"{expected / 1e6:.2f}M"


def test_top_region(client):
    r = ask(client, "which region has the highest profit?", sid="n2")
    best = orders().groupby("region").profit.sum().idxmax()
    assert best in r["headline"]
    assert r["interpretation"]["n"] == 1


def test_filters_and_conditions(client):
    r = ask(client, "show orders from Furniture with sales above 5000", sid="n3")
    d = orders()
    n = len(d[(d.category == "Furniture") & (d.sales > 5000)])
    assert r["headline"].startswith(f"{n:,} matching rows")


def test_distinct_count(client):
    r = ask(client, "how many customers do we have", sid="n4")
    assert r["kpis"][0]["value"] == str(orders().customer_name.nunique())


# ---------------------------------------------------------------- conversation memory
def test_follow_ups(client):
    ask(client, "sales by region", sid="f")
    r = ask(client, "now by category", sid="f")
    assert r["interpretation"]["dimensions"] == ["category"]
    assert r["interpretation"]["measures"] == ["sales"]
    r = ask(client, "only for 2024", sid="f")
    assert r["interpretation"]["intent"] == "breakdown" and r["interpretation"]["years"] == [2024]


def test_like_for_like_years(client):
    r = ask(client, "2024 vs 2025 sales", sid="y")
    assert any("same dates" in n for n in r["notes"])


# ---------------------------------------------------------------- connectors
def test_csv_and_excel_upload(client):
    df = pd.DataFrame({"Month": pd.date_range("2024-01-01", periods=24, freq="MS"),
                       "Store": ["Kolkata", "Mumbai"] * 12, "Revenue": range(1000, 3400, 100)})
    r = client.post("/api/connect/file", files={"files": ("stores.csv", df.to_csv(index=False).encode(), "text/csv")})
    assert r.status_code == 200
    a = ask(client, "revenue by store", sid="csv", table="stores")
    assert a["interpretation"]["dimensions"] == ["Store"]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf) as xw:
        df.to_excel(xw, sheet_name="Sales", index=False)
        df.assign(Cost=df.Revenue * 0.6).to_excel(xw, sheet_name="Costs", index=False)
    r = client.post("/api/connect/file", files={"files": ("kpis.xlsx", buf.getvalue(), "application/octet-stream")})
    assert len(r.json()["source"]["tables"]) == 2


def test_json_upload(client):
    payload = json.dumps({"data": [{"city": "Pune", "leads": 5}, {"city": "Delhi", "leads": 9}] * 5}).encode()
    r = client.post("/api/connect/file", files={"files": ("leads.json", payload, "application/json")})
    assert r.status_code == 200
    assert "Delhi" in ask(client, "which city has the most leads", sid="j", table="leads")["headline"]


def test_sql_connector(client, tmp_path):
    p = tmp_path / "hr.db"
    with sqlite3.connect(p) as con:
        pd.DataFrame({"dept": ["Ops", "Tech", "Tech", "HR"], "salary_cost": [10, 30, 25, 8]}).to_sql("payroll", con, index=False)
    r = client.post("/api/connect/sql", json={"url": f"sqlite:///{p}", "name": "HR"})
    assert r.status_code == 200
    assert "Tech" in ask(client, "salary cost by dept", sid="sql")["headline"]


def test_tableau_connector_mocked(client, monkeypatch):
    """Simulates Tableau Cloud: one workbook with two views, VizQL Data Service unavailable."""
    import app.connectors.tableau as tab

    csv_a = pd.DataFrame({"Region": ["West", "East", "South"], "Sales": [500, 300, 120]}).to_csv(index=False).encode()
    csv_b = pd.DataFrame({"Order Date": pd.date_range("2024-01-01", periods=12, freq="MS").strftime("%m/%d/%Y"),
                          "Sales": [10, 12, 13, 15, 14, 18, 20, 22, 21, 25, 28, 30]}).to_csv(index=False).encode()

    class View:
        def __init__(self, name, data):
            self.name, self.csv, self.sheet_type, self._d = name, None, "worksheet", data

    wb = types.SimpleNamespace(name="Superstore Overview", project_name="Sales", views=[])

    class Server:
        def __init__(self, url, use_server_version=True):
            self.server_address, self.auth_token = url, "tok"
            self.auth = types.SimpleNamespace(sign_in=lambda a: self)
            self.workbooks = types.SimpleNamespace(populate_views=lambda w: setattr(w, "views", [View("By Region", csv_a), View("Monthly", csv_b)]))
            self.views = types.SimpleNamespace(populate_csv=lambda v: setattr(v, "csv", [v._d]))
            self.datasources = "ds"
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(tab.TSC, "Server", Server)
    monkeypatch.setattr(tab.TSC, "Pager", lambda ep: [wb] if ep is not "ds" else [])
    r = client.post("/api/connect/tableau", json={"server_url": "https://x.online.tableau.com", "site": "acme",
                                                   "token_name": "n", "token_secret": "s"})
    assert r.status_code == 200, r.text
    names = [t["name"] for t in r.json()["source"]["tables"]]
    assert names == ["Superstore Overview / By Region", "Superstore Overview / Monthly"]
    a = ask(client, "summarize the superstore overview dashboard", sid="tab")
    assert a["interpretation"]["group"] == "Superstore Overview"
    assert len(a["charts"]) >= 2


# ---------------------------------------------------------------- learning from feedback
def test_feedback_retrains(client, tmp_path, monkeypatch):
    import app.nlu.intent_model as im
    monkeypatch.setattr(im, "FEEDBACK_PATH", str(tmp_path / "fb.jsonl"))
    monkeypatch.setattr(im, "MODEL_PATH", str(tmp_path / "m.joblib"))
    masked = "MEASURE heatmap"
    before = im.model.predict(masked)[0]
    target = "breakdown" if before != "breakdown" else "trend"
    for _ in range(3):
        client.post("/api/feedback", json={"question": "sales heatmap", "masked": masked, "intent": target})
    assert im.model.predict(masked)[0] == target
    im.model.train()  # restore a clean model for other tests


# ---------------------------------------------------------------- v2: multi-database, pulse, metrics
def _mkdb(path, base, seed):
    import numpy as np
    rng = np.random.default_rng(seed)
    d = pd.date_range("2024-01-01", "2025-06-30", freq="D")
    df = pd.DataFrame({"order_date": rng.choice(d, 800), "product": rng.choice(["Latte", "Mocha", "Espresso"], 800),
                       "revenue": rng.gamma(2, base, 800).round(2)})
    with sqlite3.connect(path) as con:
        df.to_sql("orders", con, index=False)
    return df


def test_multi_database(client, tmp_path):
    a = _mkdb(tmp_path / "shop_kolkata.db", 100, 1)
    b = _mkdb(tmp_path / "shop_mumbai.db", 150, 2)
    r = client.post("/api/connect/sql-multi", json={"urls": [f"sqlite:///{tmp_path}/shop_kolkata.db", f"sqlite:///{tmp_path}/shop_mumbai.db"],
                                                    "combine": True, "name": "Shops"})
    assert r.status_code == 200, r.text
    names = [t["name"] for t in r.json()["source"]["tables"]]
    assert "shop_kolkata.orders" in names and "orders (all databases)" in names
    combined = catalog.get("orders (all databases)").df
    assert len(combined) == len(a) + len(b) and set(combined.source_database) == {"shop_kolkata", "shop_mumbai"}
    ans = ask(client, "compare shop_kolkata vs shop_mumbai revenue", sid="mdb")
    assert ans["interpretation"]["table"] == "orders (all databases)"
    assert ans["interpretation"]["intent"] == "compare"
    assert "shop_mumbai" in ans["headline"]


def test_pulse_in_answers(client):
    r = ask(client, "how are sales doing?", sid="p1", table="orders")
    p = r["pulse"]
    d = orders()
    nov = d[(d.order_date >= "2025-11-01")].sales.sum()
    assert p["value_fmt"] == f"{nov / 1e3:.1f}K"
    kinds = {c["type"] for c in p["cards"]}
    assert "pop" in kinds and ({"drivers", "detractors"} & kinds)
    assert len(p["summary"]) >= 2


def test_metrics_endpoints(client):
    ms = client.get("/api/metrics").json()["metrics"]
    names = [m["metric"]["name"] for m in ms]
    assert "Sales" in names and "Avg Discount" in names
    disc = next(m for m in ms if m["metric"]["name"] == "Avg Discount")
    assert disc["delta_fmt"].endswith("pts")
    sales = next(m for m in ms if m["metric"]["name"] == "Sales")
    det = client.get(f"/api/metrics/{sales['metric']['id']}?grain=Q&compare=yoy").json()
    assert det["grain"] == "Q" and "last year" in det["compare_label"] and det["history"]["labels"]
