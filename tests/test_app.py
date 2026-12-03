"""End-to-end tests. Run from the project root:  pytest -q
Set IE_TEST_PG_HOST / IE_TEST_PG_USER / IE_TEST_PG_PASSWORD to also test a live PostgreSQL."""
import io
import json
import os
import sqlite3
import tempfile
import time
import types

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.catalog import catalog  # noqa: E402
from app.main import app  # noqa: E402

H = {"X-User": "tester@example.com"}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        for _ in range(60):  # demo connection loads in the background
            cs = c.get("/api/connections").json()["connections"]
            if cs and all(x["status"].get("state") == "ready" for x in cs):
                break
            time.sleep(0.25)
        yield c


def ask(c, q, sid="t", **kw):
    r = c.post("/api/ask", json={"question": q, "session_id": sid, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def orders():
    return catalog.get("orders").df


def upload(c, files):
    r = c.post("/api/wizard/upload", files=[("files", f) for f in files])
    assert r.status_code == 200, r.text
    return r.json()["upload_id"]


def wizard(c, type_, name, config=None, upload_id=None, pick=None, rules=None, **extra):
    """Runs the 4 wizard steps through the API: test -> select objects -> rules -> save."""
    t = c.post("/api/wizard/test", json={"type": type_, "config": config or {}, "upload_id": upload_id, **extra})
    assert t.status_code == 200, t.text
    objs = t.json()["objects"]
    chosen = [o for o in objs if pick is None or o["name"] in pick]
    r = c.post("/api/connections", headers=H, json={"type": type_, "name": name, "config": config or {}, "upload_id": upload_id,
                                                    "objects": chosen, "rules": rules or {}, **extra})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"]["state"] == "ready", body
    return body["connection"], objs


# ---------------------------------------------------------------- understanding
@pytest.mark.parametrize("q,intent", [
    ("hi", "help"), ("what data do you have", "list_tables"), ("what columns are in orders", "describe"),
    ("total sales", "aggregate"), ("sales by region", "breakdown"), ("top 5 customers by profit", "top_n"),
    ("which region has the highest profit", "top_n"), ("monthly sales trend", "trend"), ("compare west vs east", "compare"),
    ("2024 vs 2025 sales", "compare"), ("distribution of discount", "distribution"), ("does discount affect profit", "correlation"),
    ("any anomalies in sales", "anomaly"), ("forecast sales for next 6 months", "forecast"),
    ("show orders from Furniture with sales above 5000", "show_rows"), ("summarize the orders table", "overview"),
])
def test_intents(client, q, intent):
    assert ask(client, q, sid=q, table="orders")["interpretation"]["intent"] == intent


def test_numbers_match_pandas(client):
    d = orders()
    r = ask(client, "total sales in 2024", sid="n1", table="orders")
    assert r["kpis"][0]["value"] == f"{d[d.order_date.dt.year == 2024].sales.sum() / 1e6:.2f}M"
    r = ask(client, "which region has the highest profit?", sid="n2", table="orders")
    assert d.groupby("region").profit.sum().idxmax() in r["headline"]
    r = ask(client, "how many customers do we have", sid="n4", table="orders")
    assert r["kpis"][0]["value"] == str(d.customer_name.nunique())


def test_demo_rules_glossary(client):
    # the demo connection ships with a glossary rule "revenue" -> sales
    r = ask(client, "total revenue", sid="g1", table="orders")
    assert r["interpretation"]["measures"] == ["sales"]


def test_follow_ups(client):
    ask(client, "sales by region", sid="f", table="orders")
    r = ask(client, "now by category", sid="f", table="orders")
    assert r["interpretation"]["dimensions"] == ["category"] and r["interpretation"]["measures"] == ["sales"]
    r = ask(client, "only for 2024", sid="f", table="orders")
    assert r["interpretation"]["intent"] == "breakdown" and r["interpretation"]["years"] == [2024]


def test_pulse_block(client):
    p = ask(client, "how are sales doing?", sid="p1", table="orders")["pulse"]
    d = orders()
    assert p["value_fmt"] == f"{d[d.order_date >= '2025-11-01'].sales.sum() / 1e3:.1f}K"
    assert {"drivers", "detractors"} & {c["type"] for c in p["cards"]}


# ---------------------------------------------------------------- wizard: files
def test_excel_csv_json(client):
    df = pd.DataFrame({"Month": pd.date_range("2024-01-01", periods=24, freq="MS"), "Store": ["Kolkata", "Mumbai"] * 12,
                       "Revenue": range(1000, 3400, 100)})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf) as xw:
        df.to_excel(xw, sheet_name="Sales", index=False)
        df.assign(Cost=df.Revenue * 0.6).to_excel(xw, sheet_name="Costs", index=False)
    up = upload(client, [("kpis.xlsx", buf.getvalue(), "application/octet-stream")])
    conn, objs = wizard(client, "excel", "Excel — kpis", upload_id=up, pick={"kpis - Sales"})
    assert [o["name"] for o in objs] == ["kpis - Sales", "kpis - Costs"] and conn["tables"] == ["kpis - Sales"]
    a = ask(client, "revenue by store", sid="x1", table="kpis - Sales")
    assert a["interpretation"]["dimensions"] == ["Store"]
    up = upload(client, [("leads.json", json.dumps({"data": [{"city": "Pune", "leads": 5}, {"city": "Delhi", "leads": 9}] * 5}).encode(), "application/json")])
    wizard(client, "csv", "JSON — leads", upload_id=up)
    assert "Delhi" in ask(client, "which city has the most leads", sid="j", table="leads")["headline"]


def test_xml_pdf_folder(client):
    xml = "<orders>" + "".join(f"<order id='{i}'><city>{c}</city><amount>{a}</amount></order>"
                               for i, (c, a) in enumerate([("Pune", 10), ("Delhi", 30), ("Pune", 20)] * 4)) + "</orders>"
    up = upload(client, [("feed.xml", xml.encode(), "text/xml")])
    wizard(client, "xml", "XML — feed", upload_id=up)
    assert catalog.get("feed").df["amount"].sum() == 240

    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle
    pdf = io.BytesIO()
    data = [["Region", "Revenue"], ["North", "120"], ["South", "80"], ["East", "150"], ["West", "95"]]
    t = Table(data)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, "black")]))
    SimpleDocTemplate(pdf, pagesize=A4).build([t])
    up = upload(client, [("report.pdf", pdf.getvalue(), "application/pdf")])
    conn, objs = wizard(client, "pdf", "PDF — report", upload_id=up)
    assert objs[0]["name"] == "report p1 t1"
    assert "East" in ask(client, "which region has the highest revenue", sid="pdf", table="report p1 t1")["headline"]

    up = upload(client, [("dept/a.csv", b"team,score\nA,1\nB,2\n", "text/csv"), ("dept/b.csv", b"team,score\nC,5\nD,7\n", "text/csv")])
    conn, objs = wizard(client, "folder", "Folder — dept", upload_id=up)
    assert {o["name"] for o in objs} == {"a", "b"}


# ---------------------------------------------------------------- wizard: databases, rules, copy, multi
def _mkdb(path, base, seed):
    import numpy as np
    rng = np.random.default_rng(seed)
    d = pd.date_range("2024-01-01", "2025-06-30", freq="D")
    df = pd.DataFrame({"order_date": rng.choice(d, 800), "product": rng.choice(["Latte", "Mocha", "Espresso"], 800),
                       "status": rng.choice(["Delivered", "Cancelled"], 800, p=[.8, .2]),
                       "revenue": rng.gamma(2, base, 800).round(2), "cost": rng.gamma(2, base * .5, 800).round(2)})
    with sqlite3.connect(path) as con:
        df.to_sql("sales_orders", con, index=False)
    return df


def test_sqlite_rules_and_multi(client, tmp_path):
    a = _mkdb(tmp_path / "shop_kolkata.db", 100, 1)
    _mkdb(tmp_path / "shop_mumbai.db", 150, 2)
    rules = {"synonyms": [{"term": "turnover", "column": "revenue"}],
             "calculated": [{"name": "margin", "expression": "revenue - cost"}],
             "filters": [{"column": "status", "op": "!=", "value": "Cancelled"}],
             "directions": [{"column": "cost", "direction": "lower"}]}
    up = upload(client, [("shop_kolkata.db", (tmp_path / "shop_kolkata.db").read_bytes(), "application/octet-stream")])
    k, _ = wizard(client, "sqlite", "SQLite — shop_kolkata", upload_id=up, rules=rules)
    t = catalog.get(k["tables"][0])
    kept = a[a.status != "Cancelled"]
    assert len(t.df) == len(kept) and "margin" in t.df.columns
    r = ask(client, "total turnover", sid="k1", table=t.name)
    assert r["interpretation"]["measures"] == ["revenue"]
    assert r["kpis"][0]["value"] == f"{kept.revenue.sum() / 1e3:.1f}K"
    up = upload(client, [("shop_mumbai.db", (tmp_path / "shop_mumbai.db").read_bytes(), "application/octet-stream")])
    m, _ = wizard(client, "sqlite", "SQLite — shop_mumbai", upload_id=up)
    r = client.post("/api/connections/multi", headers=H, json={"name": "Shops", "members": [k["id"], m["id"]]})
    assert r.status_code == 200, r.text
    multi = r.json()["connection"]
    assert multi["tables"] == ["sales_orders (all sources)"]
    ans = ask(client, "compare shop_kolkata vs shop_mumbai revenue", sid="mdb")
    assert ans["interpretation"]["table"] == "sales_orders (all sources)" and ans["interpretation"]["intent"] == "compare"
    assert "shop_mumbai" in ans["headline"]
    # history: search, type filter, use-for-chat scope
    names = [c["name"] for c in client.get("/api/connections", params={"search": "shop"}).json()["connections"]]
    assert set(names) == {"Shops", "SQLite — shop_kolkata", "SQLite — shop_mumbai"}
    assert [c["name"] for c in client.get("/api/connections", params={"type": "multi"}).json()["connections"]] == ["Shops"]
    client.patch(f"/api/connections/{m['id']}/use", json={"use_for_chat": False})
    client.patch(f"/api/connections/{multi['id']}/use", json={"use_for_chat": False})
    assert not any(s["id"] == m["id"] for s in client.get("/api/sources").json()["sources"])
    # deleting a member of a 2-source multi connection removes the multi connection too
    client.delete(f"/api/connections/{m['id']}")
    assert "Shops" not in [c["name"] for c in client.get("/api/connections").json()["connections"]]


def test_copy_credentials_and_edit(client, tmp_path):
    _mkdb(tmp_path / "x.db", 100, 3)
    up = upload(client, [("x.db", (tmp_path / "x.db").read_bytes(), "application/octet-stream")])
    c1, _ = wizard(client, "sqlite", "SQLite — x", upload_id=up)
    c2, _ = wizard(client, "sqlite", "SQLite — x copy", copy_from=c1["id"])   # nothing re-entered
    assert c2["status"]["state"] == "ready"
    r = client.post("/api/connections", headers=H, json={"id": c1["id"], "connection_id": c1["id"], "type": "sqlite", "name": "SQLite — x (edited)",
                                                         "config": {}, "objects": c1["objects"], "rules": {"filters": [{"column": "product", "op": "=", "value": "Latte"}]}})
    assert r.status_code == 200 and r.json()["connection"]["name"] == "SQLite — x (edited)"
    t = catalog.get(r.json()["connection"]["tables"][0])
    assert set(t.df["product"]) == {"Latte"}


@pytest.mark.skipif(not os.environ.get("IE_TEST_PG_HOST"), reason="set IE_TEST_PG_HOST/USER/PASSWORD to test a live PostgreSQL")
def test_live_postgres(client):
    cfg = {"host": os.environ["IE_TEST_PG_HOST"], "port": "5432", "database": "sales_india",
           "username": os.environ.get("IE_TEST_PG_USER", "postgres"), "password": os.environ.get("IE_TEST_PG_PASSWORD", "")}
    dbs = client.post("/api/wizard/discover", json={"type": "postgresql", "config": cfg}).json()["databases"]
    assert "sales_india" in dbs
    conn, objs = wizard(client, "postgresql", "PostgreSQL — sales_india", config=cfg, pick={"orders"})
    assert conn["tables"][0].endswith("orders")
    bad = client.post("/api/wizard/test", json={"type": "postgresql", "config": {**cfg, "database": "nope"}})
    assert bad.status_code == 400 and "does not exist" in bad.json()["detail"]
    # the saved password is never returned
    assert "password" not in client.get(f"/api/connections/{conn['id']}").json()["config_public"]


# ---------------------------------------------------------------- wizard: Tableau & Salesforce (mocked)
def test_tableau_mocked(client, monkeypatch):
    import tableauserverclient as TSC
    csv_a = pd.DataFrame({"Region": ["West", "East", "South"], "Sales": [500, 300, 120]}).to_csv(index=False).encode()
    views = {"v1": ("By Region", csv_a)}

    class View:
        def __init__(self, vid):
            self.id, self.name, self.csv, self.sheet_type = vid, views[vid][0], None, "worksheet"
    wb = types.SimpleNamespace(name="Superstore Overview", project_name="Sales", views=[])

    class Server:
        def __init__(self, url, use_server_version=True):
            self.server_address, self.auth_token = url, "tok"
            self.auth = types.SimpleNamespace(sign_in=lambda a: self)
            self.workbooks = types.SimpleNamespace(populate_views=lambda w: setattr(w, "views", [View("v1")]))
            self.views = types.SimpleNamespace(populate_csv=lambda v: setattr(v, "csv", [views[v.id][1]]), get_by_id=lambda i: View(i))
            self.datasources = "ds"
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(TSC, "Server", Server)
    monkeypatch.setattr(TSC, "Pager", lambda ep: [] if ep == "ds" else [wb])
    cfg = {"server_url": "https://x.online.tableau.com", "site": "acme", "token_name": "n", "token_secret": "s"}
    conn, objs = wizard(client, "tableau", "Berger pulse", config=cfg)
    assert objs[0]["name"] == "Superstore Overview / By Region"
    assert "West" in ask(client, "which region has the highest sales", sid="tb", table=conn["tables"][0])["headline"]


def test_salesforce_mocked(client, monkeypatch):
    import simple_salesforce

    class Obj:
        def describe(self):
            return {"fields": [{"name": n, "type": t} for n, t in [("Id", "id"), ("StageName", "picklist"), ("Amount", "currency"), ("CloseDate", "date")]]}

    class SF:
        def __init__(self, **kw):
            self.Opportunity = Obj()
        def describe(self):
            return {"sobjects": [{"name": "Opportunity", "label": "Opportunity", "queryable": True, "layoutable": True, "custom": False},
                                 {"name": "AccountHistory", "label": "Account History", "queryable": True, "layoutable": False}]}
        def query_all(self, soql):
            assert soql.startswith("SELECT Id, StageName, Amount, CloseDate FROM Opportunity")
            return {"records": [{"attributes": {}, "Id": f"006{i}", "StageName": s, "Amount": a, "CloseDate": f"2025-0{1 + i % 9}-15"}
                                for i, (s, a) in enumerate([("Closed Won", 500), ("Prospecting", 200), ("Closed Won", 700)] * 5)]}
    monkeypatch.setattr(simple_salesforce, "Salesforce", SF)
    conn, objs = wizard(client, "salesforce", "Salesforce — DB", config={"username": "u", "password": "p", "security_token": "t"})
    assert [o["name"] for o in objs] == ["Opportunity"]
    assert "Closed Won" in ask(client, "amount by stage name", sid="sf", table="Opportunity")["headline"]


# ---------------------------------------------------------------- answer actions
def test_library_schedule_share_export_rating(client):
    res = ask(client, "sales by region", sid="act", table="orders")
    lid = client.post("/api/library", headers=H, json={"question": "sales by region", "table": "orders", "result": res}).json()["id"]
    items = client.get("/api/library").json()["items"]
    assert any(i["id"] == lid and i["created_by"] == "tester@example.com" for i in items)
    assert client.post(f"/api/library/{lid}/refresh").json()["result"]["headline"].startswith("Total sales by region")
    s = client.post("/api/schedules", headers=H, json={"question": "how are sales doing?", "table": "orders", "freq": "weekly",
                                                         "hour": 9, "weekday": 0, "tz": "Asia/Kolkata", "recipients": ["a@b.com"]}).json()
    from datetime import datetime
    from zoneinfo import ZoneInfo
    nxt = datetime.fromtimestamp(s["next_run"], ZoneInfo("Asia/Kolkata"))
    assert (nxt.weekday(), nxt.hour, nxt.minute) == (0, 9, 0)
    assert client.post(f"/api/schedules/{s['id']}/run").json()["status"].startswith("ok")
    assert client.get(f"/api/schedules/{s['id']}").json()["last_result"]["pulse"]
    sh = client.post("/api/share", headers=H, json={"question": "sales by region", "result": res}).json()
    assert client.get(sh["path"]).status_code == 200 and client.get(f"/api/share/{sh['id']}").json()["question"] == "sales by region"
    x = client.post("/api/export/xlsx", json={"title": "t", "columns": res["table"]["columns"], "rows": res["table"]["rows"]})
    assert x.status_code == 200 and pd.read_excel(io.BytesIO(x.content)).shape[0] == len(res["table"]["rows"])
    assert client.post("/api/rating", headers=H, json={"question": "q", "masked": "MEASURE by DIM", "intent": "breakdown", "rating": 1}).json()["ok"]
    assert res["elapsed_ms"] >= 0


def test_metrics(client):
    ms = client.get("/api/metrics").json()["metrics"]
    names = [m["metric"]["name"] for m in ms]
    assert "Sales" in names and "Avg Discount" in names
    disc = next(m for m in ms if m["metric"]["name"] == "Avg Discount")
    assert disc["delta_fmt"].endswith("pts")
    sales = next(m for m in ms if m["metric"]["name"] == "Sales")
    det = client.get(f"/api/metrics/{sales['metric']['id']}?grain=Q&compare=yoy").json()
    assert det["grain"] == "Q" and "last year" in det["compare_label"]


def test_feedback_retrains(client, tmp_path, monkeypatch):
    import app.nlu.intent_model as im
    monkeypatch.setattr(im, "FEEDBACK_PATH", str(tmp_path / "fb.jsonl"))
    monkeypatch.setattr(im, "MODEL_PATH", str(tmp_path / "m.joblib"))
    masked = "MEASURE heatmap"
    target = "breakdown" if im.model.predict(masked)[0] != "breakdown" else "trend"
    for _ in range(3):
        client.post("/api/feedback", json={"question": "sales heatmap", "masked": masked, "intent": target})
    assert im.model.predict(masked)[0] == target
    im.model.train()
