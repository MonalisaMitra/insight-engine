"""Connector tests: real protocols against a local mock server, real PostgreSQL/DuckDB where available,
mocked cloud SDKs, and a driver smoke test (every native driver must fail *cleanly* on an unreachable host)."""
import base64
import io
import json
import os
import socket
import tempfile
import threading
import time
import types

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import httpx  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse, PlainTextResponse  # noqa: E402

from app import extra_sources as X  # noqa: E402
from app import sources  # noqa: E402

PG = {"host": os.environ.get("IE_TEST_PG_HOST", ""), "port": "5432", "database": "sales_india",
      "username": os.environ.get("IE_TEST_PG_USER", "reader"), "password": os.environ.get("IE_TEST_PG_PASSWORD", "")}


def names(objs):
    return [o["name"] for o in objs]


def run(type_, cfg, files=None, pick=None):
    objs, _ = sources.list_objects(type_, cfg, files or [])
    chosen = [o for o in objs if pick is None or o["name"] in pick]
    frames, warns = sources.load(type_, cfg, chosen, files or [])
    assert not warns, warns
    return objs, {n: df for n, df, _, _ in frames}


def test_every_screenshot_connector_is_registered():
    """Still registered (saved connections keep working), even though the wizard shows only 10."""
    labels = {t["label"] for t in sources.public_types(include_hidden=True)}
    wanted = """Alibaba AnalyticDB for MySQL|Alibaba Data Lake Analytics|Amazon Athena|Amazon Aurora for MySQL|Amazon Redshift|Amazon S3|
    Amazon S3 (deprecated)|AtScale by Atscale|Azure Data Lake Storage Gen2|Azure SQL Database|Azure Synapse Analytics|Box|
    ClickHouse JDBC by ClickHouse, Inc.|Cloudera|Databricks|dbt Semantic Layer by dbt Labs|Denodo (deprecated)|Denodo JDBC by Denodo Technologies|
    Dremio|Dropbox|DuckDB by MotherDuck|Esri|Exasol|Firebolt Connector by Firebolt|Google Analytics 4 (deprecated)|Google BigQuery|
    Google BigQuery (JDBC)|Google Cloud SQL|Google Drive|Impala|Incorta Connector by Incorta|Kyvos|Looker by Google|MariaDB|
    Marketing Cloud Intelligence|Microsoft SQL Server|MongoDB BI Connector (deprecated)|MongoDB SQL Interface by MongoDB|MySQL|OData|
    OneDrive and SharePoint Online|Oracle|Palantir Foundry Datasets by Palantir|PostgreSQL|Presto|REST API|Salesforce|Salesforce Data Cloud|
    SharePoint Lists (deprecated)|SharePoint Lists (JDBC)|SingleStore|Snowflake|Spark SQL|Starburst by Starburst|Tableau Semantics|Teradata|Vertica|Tableau"""
    missing = [w.strip() for w in wanted.split("|") if w.strip() not in labels]
    assert not missing, missing


# ----------------------------------------------------------------------------- real PostgreSQL protocol family
@pytest.mark.skipif(not PG["host"], reason="set IE_TEST_PG_HOST/USER/PASSWORD")
@pytest.mark.parametrize("type_,extra", [("postgresql", {}), ("redshift", {"port": "5432"}), ("incorta", {"port": "5432"}),
                                         ("denodo", {"port": "5432"}), ("denodo_jdbc", {"port": "5432"}), ("cloud_sql", {"engine": "PostgreSQL"})])
def test_postgres_protocol_family(type_, extra):
    objs, frames = run(type_, {**PG, **extra}, pick={"orders"})
    assert "orders" in names(objs) and len(frames["orders"]) > 100


def test_duckdb_file(tmp_path):
    import duckdb
    p = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(p))
    con.execute("CREATE TABLE sales AS SELECT range AS id, 'Kolkata' AS city, range * 10 AS amount FROM range(50)")
    con.execute("CREATE SCHEMA mart; CREATE VIEW mart.big AS SELECT * FROM sales WHERE amount > 200")
    con.close()
    files = [("shop.duckdb", p.read_bytes())]
    objs, frames = run("duckdb", {}, files)
    assert set(names(objs)) == {"sales", "mart.big"} and frames["sales"]["amount"].sum() == 12250


# ----------------------------------------------------------------------------- local mock server speaking the real protocols
mock = FastAPI()
ORD = pd.DataFrame({"region": ["West", "East", "South", "North"] * 5, "amount": range(20)})


@mock.post("/v1/statement")
async def trino_stmt(req: Request):
    sql = (await req.body()).decode()
    flavor = "presto" if "x-presto-user" in req.headers else "trino"
    if "information_schema.tables" in sql:
        data = [["sales", "orders", "BASE TABLE"], ["sales", "orders_v", "VIEW"]]
        cols = ["table_schema", "table_name", "table_type"]
    else:
        assert '"orders"' in sql and "LIMIT" in sql
        data, cols = ORD.values.tolist()[:10], list(ORD.columns)
    # first page: columns only + nextUri (exercise paging)
    return {"id": "q1", "columns": [{"name": c} for c in cols], "nextUri": f"http://{req.headers['host']}/v1/statement/q1/1?data={json.dumps(data)}&flavor={flavor}"}


@mock.get("/v1/statement/q1/1")
async def trino_page(data: str, flavor: str):
    return {"id": "q1", "data": json.loads(data)}


@mock.get("/odata/")
async def odata_root():
    return {"@odata.context": "$metadata", "value": [{"name": "Orders", "kind": "EntitySet", "url": "Orders"}, {"name": "Top", "kind": "FunctionImport", "url": "Top"}]}


@mock.get("/odata/Orders")
async def odata_orders(req: Request):
    rows = [{"OrderID": i, "Region": r, "Amount": a, "__deferred": {}} for i, (r, a) in enumerate(ORD.values.tolist())]
    if req.query_params.get("page") == "2":
        return {"value": rows[10:]}
    return {"value": rows[:10], "@odata.nextLink": f"http://{req.headers['host']}/odata/Orders?page=2"}


@mock.get("/rest/orders")
async def rest_orders(req: Request, page: int = 1):
    assert req.headers.get("authorization") == "Bearer abc"
    rows = ORD.to_dict("records")
    return {"data": {"items": rows[(page - 1) * 10: page * 10]}, "links": {"next": f"http://{req.headers['host']}/rest/orders?page=2" if page == 1 else None}}


@mock.get("/arcgis/FeatureServer")
async def esri_root():
    return {"layers": [{"id": 0, "name": "Stores", "geometryType": "esriGeometryPoint"}], "tables": []}


@mock.get("/arcgis/FeatureServer/0/query")
async def esri_query(resultOffset: int = 0):
    feats = [{"attributes": {"store": f"S{i}", "sales": i * 100, "opened": 1704067200000 + i * 86400000}} for i in range(resultOffset, min(resultOffset + 7, 12))]
    return {"fields": [{"name": "store", "type": "esriFieldTypeString"}, {"name": "sales", "type": "esriFieldTypeDouble"},
                       {"name": "opened", "type": "esriFieldTypeDate"}], "features": feats, "exceededTransferLimit": resultOffset + 7 < 12}


@mock.post("/looker/api/4.0/login")
async def looker_login():
    return {"access_token": "tok"}


@mock.get("/looker/api/4.0/looks")
async def looker_looks(req: Request):
    assert req.headers["authorization"] == "token tok"
    return [{"id": 7, "title": "Revenue by region", "folder": {"name": "Shared"}}]


@mock.get("/looker/api/4.0/looks/7/run/json")
async def looker_run():
    return [{"orders.region": r, "orders.amount": a} for r, a in ORD.values.tolist()]


@mock.post("/dbt/graphql")
async def dbt(req: Request):
    q = (await req.json())["query"]
    if "metrics(" in q:
        return {"data": {"metrics": [{"name": "revenue", "description": "Total revenue", "type": "SIMPLE"}]}}
    if "createQuery" in q:
        assert 'name: "metric_time", grain: MONTH' in q
        return {"data": {"createQuery": {"queryId": "Q1"}}}
    import pyarrow as pa
    tbl = pa.table({"metric_time__month": pd.date_range("2025-01-01", periods=6, freq="MS"), "revenue": [10.0, 12, 15, 14, 18, 21]})
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, tbl.schema) as w:
        w.write_table(tbl)
    return {"data": {"query": {"status": "SUCCESSFUL", "error": None, "arrowResult": base64.b64encode(sink.getvalue().to_pybytes()).decode()}}}


@mock.get("/foundry/api/v1/datasets/{rid}")
async def foundry_ds(rid: str):
    return {"rid": rid, "name": "orders_clean"}


@mock.get("/foundry/api/v1/datasets/{rid}/readTable")
async def foundry_read(rid: str, format: str):
    assert format == "CSV"
    return PlainTextResponse(ORD.to_csv(index=False))


@mock.post("/mci/query")
async def mci(req: Request):
    body = await req.json()
    assert body["brandId"] == "42" and body["dimensions"] == ["Day"]
    return {"queryResponseData": {"headers": ["Day", "Impressions", "Clicks"], "rows": [["2025-01-01", 1000, 30], ["2025-01-02", 1200, 41]]}}


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture(scope="module")
def server():
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(mock, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True


@pytest.mark.parametrize("type_", ["presto", "starburst"])
def test_presto_trino(server, type_):
    port = server.rsplit(":", 1)[1]
    cfg = {"host": "127.0.0.1", "port": port, "catalog": "hive", "username": "monalisa", "ssl": False}
    objs, frames = run(type_, cfg, pick={"sales.orders"})
    assert names(objs) == ["sales.orders", "sales.orders_v"] and list(frames["sales.orders"].columns) == ["region", "amount"]


def test_odata_rest_esri(server):
    objs, frames = run("odata", {"url": f"{server}/odata"})
    assert names(objs) == ["Orders"] and len(frames["Orders"]) == 20 and "__deferred" not in frames["Orders"]
    objs, frames = run("rest_api", {"url": f"{server}/rest/orders", "records_path": "data.items", "next_path": "links.next",
                                    "headers": '{"Authorization": "Bearer abc"}', "table_name": "orders_api"})
    assert len(frames["orders_api"]) == 20
    objs, frames = run("esri", {"url": f"{server}/arcgis/FeatureServer"})
    df = frames["Stores"]
    assert len(df) == 12 and str(df["opened"].dtype).startswith("datetime64")


def test_looker_dbt_foundry_mci(server):
    objs, frames = run("looker", {"base_url": f"{server}/looker", "client_id": "a", "client_secret": "b"})
    assert names(objs) == ["Revenue by region (look 7)"] and len(frames["Revenue by region (look 7)"]) == 20
    objs, frames = run("dbt_sl", {"graphql_url": f"{server}/dbt/graphql", "environment_id": "1", "token": "t", "grain": "MONTH"})
    assert names(objs) == ["revenue"] and frames["revenue"]["revenue"].sum() == 90
    objs, frames = run("foundry", {"stack_url": f"{server}/foundry", "token": "t", "datasets": "ri.foundry.main.dataset.1"})
    assert len(frames["orders_clean"]) == 20
    objs, frames = run("mci", {"token": "t", "workspace_id": "42", "api_url": f"{server}/mci"}, pick={"Performance by Day"})
    assert frames["Performance by Day"]["Clicks"].sum() == 71


# ----------------------------------------------------------------------------- mocked cloud APIs (httpx MockTransport / SDK stubs)
def _patch_httpx(monkeypatch, handler):
    transport = httpx.MockTransport(handler)

    def call(method):
        def f(url, **kw):
            with httpx.Client(transport=transport, follow_redirects=True) as c:
                return c.request(method, url, **{k: v for k, v in kw.items() if k not in ("timeout", "follow_redirects")})
        return f
    fake = types.SimpleNamespace(get=call("GET"), post=call("POST"), request=lambda m, url, **kw: call(m)(url, **kw),
                                 HTTPStatusError=httpx.HTTPStatusError, Client=httpx.Client)
    monkeypatch.setattr(X, "httpx", fake)


CSV = ORD.to_csv(index=False).encode()


def test_box_dropbox_graph(monkeypatch):
    def handler(req: httpx.Request):
        u = str(req.url)
        if "api.box.com/2.0/folders" in u:
            return httpx.Response(200, json={"entries": [{"type": "file", "id": "11", "name": "orders.csv"}, {"type": "file", "id": "12", "name": "notes.docx"}]})
        if "api.box.com/2.0/files/11/content" in u:
            return httpx.Response(200, content=CSV)
        if "dropboxapi.com/2/files/list_folder" in u:
            return httpx.Response(200, json={"entries": [{".tag": "file", "name": "orders.csv", "path_lower": "/r/orders.csv"}]})
        if "content.dropboxapi.com/2/files/download" in u:
            assert json.loads(req.headers["Dropbox-API-Arg"])["path"] == "/r/orders.csv"
            return httpx.Response(200, content=CSV)
        if "login.microsoftonline.com" in u:
            return httpx.Response(200, json={"access_token": "g"})
        if u.endswith("/sites/contoso.sharepoint.com:/sites/Ops"):
            return httpx.Response(200, json={"id": "site1"})
        if "/sites/site1/lists?" in u or u.endswith("/sites/site1/lists"):
            return httpx.Response(200, json={"value": [{"id": "L1", "displayName": "Tickets", "list": {"template": "genericList"}}]})
        if "/lists/L1/items" in u:
            return httpx.Response(200, json={"value": [{"fields": {"Title": f"T{i}", "Priority": p, "@odata.etag": "x"}} for i, p in enumerate(["High", "Low", "High"])]})
        if "/users/me@contoso.com/drive/root" in u:
            return httpx.Response(200, json={"value": [{"name": "orders.csv", "file": {}, "@microsoft.graph.downloadUrl": "https://dl.example/orders.csv"}]})
        if u == "https://dl.example/orders.csv":
            return httpx.Response(200, content=CSV)
        return httpx.Response(404, json={"error": u})
    _patch_httpx(monkeypatch, handler)
    objs, frames = run("box", {"access_token": "t", "folder_id": "0"})
    assert names(objs) == ["orders.csv"] and len(frames["orders"]) == 20
    objs, frames = run("dropbox", {"access_token": "t", "path": "/r"})
    assert len(frames["orders"]) == 20
    g = {"tenant_id": "t", "client_id": "c", "client_secret": "s"}
    objs, frames = run("sharepoint_lists", {**g, "site_url": "https://contoso.sharepoint.com/sites/Ops"})
    assert names(objs) == ["Tickets"] and list(frames["Tickets"].columns) == ["Title", "Priority"]
    objs, frames = run("onedrive_sharepoint", {**g, "mode": "OneDrive (user)", "user_principal": "me@contoso.com", "folder_path": "Reports"})
    assert len(frames["orders"]) == 20


def test_s3_and_adls(monkeypatch):
    import boto3

    class S3:
        def get_paginator(self, _):
            return types.SimpleNamespace(paginate=lambda **kw: [{"Contents": [{"Key": "rep/orders.csv"}, {"Key": "rep/readme.md"}]}])

        def get_object(self, Bucket, Key):
            return {"Body": io.BytesIO(CSV)}
    monkeypatch.setattr(boto3, "client", lambda *a, **k: S3())
    objs, frames = run("s3", {"bucket": "b", "aws_access_key_id": "a", "aws_secret_access_key": "s"})
    assert names(objs) == ["rep/orders.csv"] and len(frames["orders"]) == 20
    objs, frames = run("s3_deprecated", {"bucket": "b", "aws_access_key_id": "a", "aws_secret_access_key": "s"})
    assert len(frames["orders"]) == 20
    import azure.storage.blob as azb

    class Cont:
        def list_blobs(self, name_starts_with=None):
            return [types.SimpleNamespace(name="lake/orders.csv")]

        def download_blob(self, n):
            return types.SimpleNamespace(readall=lambda: CSV)

    class Svc:
        def __init__(self, *a, **k):
            pass

        def get_container_client(self, c):
            return Cont()
    monkeypatch.setattr(azb, "BlobServiceClient", Svc)
    objs, frames = run("adls", {"account": "acct", "container": "c", "account_key": "k"})
    assert len(frames["orders"]) == 20


def test_data_cloud_and_semantics(monkeypatch):
    import simple_salesforce
    monkeypatch.setattr(simple_salesforce, "Salesforce", lambda **kw: types.SimpleNamespace(sf_instance="acme.my.salesforce.com", session_id="sess"))

    def handler(req: httpx.Request):
        u = str(req.url)
        assert req.headers["authorization"] == "Bearer sess"
        if u.endswith("/ssot/metadata"):
            return httpx.Response(200, json={"metadata": [{"name": "ssot__SalesOrder__dlm", "displayName": "Sales Order", "category": "Engagement"}]})
        if u.endswith("/ssot/queryv2"):
            return httpx.Response(200, json={"data": [["West", 10], ["East", 20]], "done": False, "nextBatchId": "B2",
                                             "metadata": {"amount__c": {"placeInOrder": 1}, "region__c": {"placeInOrder": 0}}})
        if u.endswith("/ssot/queryv2/B2"):
            return httpx.Response(200, json={"data": [["South", 5]], "done": True})
        if u.endswith("/ssot/semantic/models"):
            return httpx.Response(200, json={"items": [{"apiName": "Sales_Model", "label": "Sales Model"}]})
        if u.endswith("/ssot/semantic/models/Sales_Model"):
            return httpx.Response(200, json={"semanticDataObjects": [{"apiName": "Orders", "label": "Orders", "dataObjectName": "ssot__SalesOrder__dlm",
                                                                      "semanticDimensions": [{"apiName": "Region"}], "semanticMeasurements": [{"apiName": "Amount"}]}]})
        if u.endswith("/semantic-engine/gateway"):
            body = json.loads(req.content)
            assert body["semanticModelApiName"] == "Sales_Model" and len(body["structuredSemanticQuery"]["fields"]) == 2
            return httpx.Response(200, json={"columns": [{"name": "Region"}, {"name": "Amount"}], "data": [["West", 10], ["East", 20]]})
        return httpx.Response(404)
    _patch_httpx(monkeypatch, handler)
    sf = {"username": "u", "password": "p", "security_token": "t"}
    objs, frames = run("sf_data_cloud", sf)
    df = frames["ssot__SalesOrder__dlm"]
    assert list(df.columns) == ["region__c", "amount__c"] and len(df) == 3
    objs, frames = run("tableau_semantics", sf)
    assert names(objs) == ["Sales Model / Orders"] and frames["Sales Model / Orders"]["Amount"].sum() == 30


def test_google_drive_and_ga4(monkeypatch):
    from google.oauth2 import service_account
    fake_creds = types.SimpleNamespace(token="gtok", refresh=lambda req: None)
    monkeypatch.setattr(service_account.Credentials, "from_service_account_info", classmethod(lambda cls, info, scopes=None: fake_creds))
    xl = io.BytesIO()
    ORD.to_excel(xl, index=False)

    def handler(req: httpx.Request):
        u = str(req.url)
        assert req.headers["authorization"] == "Bearer gtok"
        if "drive/v3/files?" in u and "export" not in u and "alt=media" not in u:
            return httpx.Response(200, json={"files": [{"id": "S1", "name": "Budget", "mimeType": "application/vnd.google-apps.spreadsheet"},
                                                       {"id": "F1", "name": "orders.csv", "mimeType": "text/csv"}]})
        if "/files/S1/export" in u:
            return httpx.Response(200, content=xl.getvalue())
        if "/files/F1" in u:
            return httpx.Response(200, content=CSV)
        if "analyticsdata.googleapis.com" in u:
            return httpx.Response(200, json={"dimensionHeaders": [{"name": "date"}], "metricHeaders": [{"name": "activeUsers"}],
                                             "rows": [{"dimensionValues": [{"value": "20250101"}], "metricValues": [{"value": "120"}]}]})
        return httpx.Response(404)
    _patch_httpx(monkeypatch, handler)
    sa = json.dumps({"type": "service_account"})
    objs, frames = run("gdrive", {"folder_id": "fold", "service_account_json": sa})
    assert set(names(objs)) == {"Budget.xlsx", "orders.csv"} and set(frames) == {"Budget", "orders"}
    objs, frames = run("ga4", {"property_id": "1", "service_account_json": sa}, pick={"Traffic by date"})
    assert str(frames["Traffic by date"]["date"].dtype).startswith("datetime64")


# ----------------------------------------------------------------------------- driver smoke test: unreachable host -> clean error
CLOSED = {"host": "127.0.0.1", "port": "1", "database": "db", "username": "u", "password": "p"}


@pytest.mark.parametrize("type_,cfg", [
    ("mysql", CLOSED), ("mariadb", CLOSED), ("singlestore", CLOSED), ("aurora_mysql", CLOSED), ("alibaba_adb_mysql", CLOSED),
    ("alibaba_dla", CLOSED), ("mongodb_bi", CLOSED), ("mssql", CLOSED), ("azure_sql", CLOSED), ("azure_synapse", CLOSED),
    ("oracle", CLOSED), ("cloud_sql", {**CLOSED, "engine": "MySQL"}), ("clickhouse", {**CLOSED, "ssl": False}),
    ("vertica", CLOSED), ("teradata", CLOSED), ("exasol", CLOSED), ("impala", CLOSED), ("cloudera", CLOSED), ("spark_sql", CLOSED),
    ("kyvos", CLOSED), ("atscale", CLOSED), ("presto", {**CLOSED, "catalog": "hive", "ssl": False}),
    ("starburst", {**CLOSED, "catalog": "hive", "ssl": False}), ("dremio", CLOSED),
    ("mongodb_sql", {"uri": "mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=1500", "database": "db"}),
])
def test_driver_fails_cleanly(type_, cfg):
    with pytest.raises(Exception) as ei:
        sources.list_objects(type_, cfg, [])
    assert not isinstance(ei.value, (ImportError, ModuleNotFoundError, AttributeError, TypeError, KeyError, NameError)), repr(ei.value)


@pytest.mark.parametrize("mod", ["snowflake.connector", "databricks.sql", "pyathena", "google.cloud.bigquery", "db_dtypes", "clickhouse_connect",
                                 "pyexasol", "firebolt.db", "teradatasql", "vertica_python", "impala.dbapi", "pymongo", "azure.storage.blob",
                                 "duckdb", "boto3", "pyarrow.flight", "google.oauth2.service_account", "pymysql", "pymssql", "oracledb", "psycopg2"])
def test_driver_imports(mod):
    __import__(mod)


def test_tableau_site_parsing_and_sign_in_errors(monkeypatch):
    from app.sources import _tableau_target
    assert _tableau_target({"server_url": "https://prod-apsoutheast-b.online.tableau.com/#/site/demoorg/home", "site": "demo org"}) == \
        ("https://prod-apsoutheast-b.online.tableau.com", "demoorg")
    assert _tableau_target({"server_url": "prod-apsoutheast-b.online.tableau.com/", "site": " acme "}) == ("https://prod-apsoutheast-b.online.tableau.com", "acme")
    with pytest.raises(ValueError, match="content URL"):
        _tableau_target({"server_url": "https://prod-apsoutheast-b.online.tableau.com", "site": "demo org"})
    import tableauserverclient as TSC
    from tableauserverclient.server.endpoint.exceptions import FailedSignInError

    class Auth:
        def sign_in(self, a):
            raise FailedSignInError("401001", "Signin Error", "Error signing in to Tableau Server")

    class Srv:
        def __init__(self, *a, **k):
            self.auth = Auth()
    monkeypatch.setattr(TSC, "Server", Srv)
    with pytest.raises(ValueError, match="401001.*PAT name"):
        sources.list_objects("tableau", {"server_url": "https://x.online.tableau.com", "site": "acme", "token_name": "n", "token_secret": "s"}, [])
    from app.main import friendly
    assert "401001" in friendly(FailedSignInError("401001", "Signin Error", "bad token"))
