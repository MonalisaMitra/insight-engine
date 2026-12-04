"""The full connector catalogue (mirrors Tableau's "Connect to Data" list).

Implementation families
  * SQLAlchemy engines .............. MySQL-, PostgreSQL- and SQL-Server-compatible databases, Oracle (see sources.db_url)
  * Native DB-API drivers ........... Snowflake, Databricks, Athena, BigQuery, ClickHouse, Exasol, Firebolt, Teradata,
                                       Vertica, Hive/Impala/Spark (impyla), DuckDB/MotherDuck, MongoDB
  * Wire protocols written here ..... Presto / Trino / Starburst (HTTP statement protocol), Dremio (Arrow Flight)
  * REST / GraphQL APIs ............. Looker, dbt Semantic Layer, Esri ArcGIS, OData, REST API, Google Analytics 4,
                                       Palantir Foundry, Marketing Cloud Intelligence, Salesforce Data Cloud, Tableau Semantics
  * Cloud storage (files) ........... Amazon S3, Azure Data Lake Gen2, Box, Dropbox, Google Drive, OneDrive & SharePoint,
                                       SharePoint Lists
Every family exposes list_objects(type, config, files) and load(type, config, objects, files, limit).
Drivers are imported lazily, so an unused connector costs no memory.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import time

import httpx
import pandas as pd

ROW_LIMIT = int(os.environ.get("IE_ROW_LIMIT", 200_000))
FILE_EXT = (".csv", ".tsv", ".txt", ".xlsx", ".xls", ".xlsm", ".json", ".parquet", ".xml", ".pdf")


# ============================================================================ field helpers
def F(key, label, **kw):
    return {"key": key, "label": label, **kw}


def host(ph="db.example.com"):
    return F("host", "Host", placeholder=ph, required=True, half=True)


def port(p):
    return F("port", "Port", default=str(p), half=True)


def user(req=True):
    return F("username", "Username", placeholder="read_only_user", required=req, half=True)


def pwd(req=False, label="Password"):
    return F("password", label, type="password", secret=True, required=req, half=True)


def db(label="Database", req=True, ph="analytics"):
    return F("database", label, placeholder=ph, required=req)


SCHEMA = F("schema", "Schema (optional)", placeholder="all schemas", advanced=True)
SSL = F("ssl", "Use SSL/TLS", type="checkbox", default=True, advanced=True)
SA_JSON = F("service_account_json", "Service account key (JSON)", type="textarea", secret=True, required=True,
            placeholder='{"type": "service_account", "project_id": "...", ...}')
GRAPH = [F("tenant_id", "Tenant ID", required=True, half=True), F("client_id", "Client (app) ID", required=True, half=True),
         F("client_secret", "Client secret", type="password", secret=True, required=True)]
SF_AUTH = [F("username", "Username", placeholder="you@company.com", half=True),
           F("password", "Password", type="password", secret=True, half=True),
           F("security_token", "Security token", type="password", secret=True, half=True),
           F("domain", "Domain", default="login", options=["login", "test"], half=True),
           F("instance_url", "…or Instance URL", placeholder="https://mycompany.my.salesforce.com", advanced=True),
           F("access_token", "…with Access token", type="password", secret=True, advanced=True)]


def T(label, group, badge, color, fields, family, **kw):
    return {"label": label, "group": group, "badge": badge, "color": color, "fields": fields, "family": family, **kw}


MYSQL_FIELDS = [host(), port(3306), db(), user(), pwd()]
PG = lambda p=5432, dbl="Database": [host(), port(p), db(dbl), user(), pwd(), SCHEMA, F("sslmode", "SSL mode", default="prefer", advanced=True, options=["disable", "prefer", "require", "verify-full"])]  # noqa: E731
MSSQL = lambda ph="db.example.com": [host(ph), port(1433), db(), user(), pwd(), SCHEMA]  # noqa: E731
HS2 = lambda p, auth="PLAIN", http=False, http_path="", note="": [  # noqa: E731
    host(), port(p), F("database", "Database / schema", default="default", placeholder="default"), user(False), pwd(),
    F("auth_mechanism", "Authentication", default=auth, options=["PLAIN", "LDAP", "NOSASL", "GSSAPI", "JWT"], advanced=True),
    F("use_http_transport", "HTTP transport", type="checkbox", default=http, advanced=True),
    F("http_path", "HTTP path", default=http_path, advanced=True), F("ssl", "Use SSL/TLS", type="checkbox", default=http, advanced=True)]
TRINO = lambda p=443, ssl=True: [host(), port(p), F("catalog", "Catalog", required=True, placeholder="hive", half=True),  # noqa: E731
                                 F("schema", "Schema (optional)", half=True), F("username", "Username", required=True, half=True),
                                 pwd(), F("ssl", "Use HTTPS", type="checkbox", default=ssl, advanced=True)]

EXTRA_TYPES: dict[str, dict] = {
    # ------------------------------------------------------------------ MySQL-compatible (SQLAlchemy + PyMySQL)
    "alibaba_adb_mysql": T("Alibaba AnalyticDB for MySQL", "databases", "ADB", "#ff6a00", MYSQL_FIELDS, "sqlalchemy", engine="mysql"),
    "alibaba_dla": T("Alibaba Data Lake Analytics", "databases", "DLA", "#ff6a00", [host(), port(10000), db(), user(), pwd()], "sqlalchemy", engine="mysql"),
    "aurora_mysql": T("Amazon Aurora for MySQL", "databases", "AUR", "#ff9900", MYSQL_FIELDS + [SSL], "sqlalchemy", engine="mysql_ssl"),
    "mariadb": T("MariaDB", "databases", "Ma", "#003545", MYSQL_FIELDS, "sqlalchemy", engine="mysql"),
    "singlestore": T("SingleStore", "databases", "S2", "#aa00ff", MYSQL_FIELDS + [SSL], "sqlalchemy", engine="mysql_ssl"),
    "mongodb_bi": T("MongoDB BI Connector (deprecated)", "databases", "MBI", "#00684a", [host(), port(3307), db(), user(), pwd(), SSL], "sqlalchemy", engine="mysql_ssl"),
    # ------------------------------------------------------------------ PostgreSQL wire protocol (psycopg2)
    "redshift": T("Amazon Redshift", "databases", "RS", "#8c4fff", PG(5439), "sqlalchemy", engine="postgresql"),
    "incorta": T("Incorta Connector by Incorta", "databases", "Inc", "#00a3e0", PG(5436, "Tenant / database"), "sqlalchemy", engine="postgresql",
                 hint="Uses Incorta's SQL interface (PostgreSQL protocol, default port 5436)."),
    "denodo": T("Denodo (deprecated)", "databases", "Dn", "#e4002b", PG(9996, "Virtual database"), "sqlalchemy", engine="postgresql",
                hint="Connects to Denodo VDP's PostgreSQL-compatible ODBC port (default 9996)."),
    "denodo_jdbc": T("Denodo JDBC by Denodo Technologies", "databases", "Dn", "#e4002b", PG(9996, "Virtual database"), "sqlalchemy", engine="postgresql",
                     hint="Denodo's JDBC listener is Java-only; Insight Engine uses the same VDP server's PostgreSQL-compatible port (9996)."),
    # ------------------------------------------------------------------ SQL Server family (pymssql)
    "azure_sql": T("Azure SQL Database", "databases", "AzS", "#0078d4", MSSQL("myserver.database.windows.net"), "sqlalchemy", engine="mssql"),
    "azure_synapse": T("Azure Synapse Analytics", "databases", "Syn", "#0078d4", MSSQL("myworkspace.sql.azuresynapse.net"), "sqlalchemy", engine="mssql"),
    "cloud_sql": T("Google Cloud SQL", "databases", "CSQ", "#4285f4",
                   [F("engine", "Engine", default="PostgreSQL", options=["PostgreSQL", "MySQL", "SQL Server"]), host("34.93.x.x"),
                    F("port", "Port (blank = engine default)", half=True), db(), user(), pwd(), SCHEMA], "sqlalchemy", engine="cloud_sql",
                   hint="Use the instance's public IP and add Render's outbound IPs to Authorized networks."),
    # ------------------------------------------------------------------ native drivers
    "snowflake": T("Snowflake", "databases", "SF", "#29b5e8",
                   [F("account", "Account identifier", placeholder="xy12345.ap-south-1", required=True), F("username", "Username", required=True, half=True),
                    pwd(), F("warehouse", "Warehouse", half=True), F("role", "Role", half=True), F("database", "Database", required=True, half=True),
                    F("schema", "Schema (optional)", half=True)], "dbapi"),
    "databricks": T("Databricks", "databases", "DBX", "#ff3621",
                    [F("server_hostname", "Server hostname", placeholder="adb-123.4.azuredatabricks.net", required=True),
                     F("http_path", "HTTP path", placeholder="/sql/1.0/warehouses/abc123", required=True),
                     F("access_token", "Personal access token", type="password", secret=True, required=True),
                     F("catalog", "Catalog", default="hive_metastore", half=True), F("schema", "Schema (optional)", half=True)], "dbapi"),
    "athena": T("Amazon Athena", "databases", "Ath", "#ff9900",
                [F("region", "AWS region", default="ap-south-1", half=True), F("work_group", "Workgroup", default="primary", half=True),
                 F("s3_staging_dir", "S3 output location", placeholder="s3://my-athena-results/", required=True),
                 F("aws_access_key_id", "Access key ID", required=True, half=True),
                 F("aws_secret_access_key", "Secret access key", type="password", secret=True, required=True, half=True),
                 F("database", "Database (catalog schema)", default="default")], "dbapi"),
    "bigquery": T("Google BigQuery", "databases", "BQ", "#4285f4",
                  [F("project", "Project ID", placeholder="my-gcp-project", required=True), F("dataset", "Dataset (optional)"), SA_JSON], "dbapi"),
    "bigquery_jdbc": T("Google BigQuery (JDBC)", "databases", "BQ", "#4285f4",
                       [F("project", "Project ID", required=True), F("dataset", "Dataset (optional)"), SA_JSON], "dbapi", impl="bigquery",
                       hint="Same BigQuery Storage/REST access as the BigQuery connector — no JDBC driver needed."),
    "clickhouse": T("ClickHouse JDBC by ClickHouse, Inc.", "databases", "CH", "#a39e00",
                    [host("abc.clickhouse.cloud"), port(8443), db(req=False, ph="default"), user(), pwd(), F("ssl", "HTTPS", type="checkbox", default=True, advanced=True)], "dbapi"),
    "exasol": T("Exasol", "databases", "Exa", "#00b1e1", [host(), port(8563), user(), pwd(), F("schema", "Schema (optional)")], "dbapi"),
    "firebolt": T("Firebolt Connector by Firebolt", "databases", "FB", "#ff2b2b",
                  [F("client_id", "Service account ID", required=True, half=True), F("client_secret", "Service account secret", type="password", secret=True, required=True, half=True),
                   F("account_name", "Account name", required=True, half=True), F("engine_name", "Engine name", required=True, half=True), db()], "dbapi"),
    "teradata": T("Teradata", "databases", "TD", "#f37440", [host(), user(), pwd(), db("Database", True, "DBC")], "dbapi"),
    "vertica": T("Vertica", "databases", "Ve", "#0e7ac4", [host(), port(5433), db(), user(), pwd(), SCHEMA], "dbapi"),
    "impala": T("Impala", "databases", "Imp", "#2b2b2b", HS2(21050, "NOSASL"), "hs2"),
    "cloudera": T("Cloudera", "databases", "CDP", "#f96702", HS2(443, "LDAP", True, "cliservice"), "hs2",
                  hint="Cloudera Data Warehouse / Hive or Impala over HiveServer2 (HTTP + LDAP by default)."),
    "spark_sql": T("Spark SQL", "databases", "Spk", "#e25a1c", HS2(10000, "PLAIN"), "hs2", hint="Spark Thrift Server (HiveServer2 protocol)."),
    "kyvos": T("Kyvos", "databases", "Kyv", "#1a73e8", HS2(443, "PLAIN", True, "kyvos/sql"), "hs2", hint="Kyvos SQL interface (HiveServer2 over HTTP)."),
    "atscale": T("AtScale by Atscale", "databases", "AtS", "#1d4ed8", HS2(11111, "PLAIN", False, ""), "hs2", hint="AtScale's HiveServer2 (Thrift) endpoint."),
    "duckdb": T("DuckDB by MotherDuck", "databases", "DD", "#9a8f00",
                [F("database", "MotherDuck database", placeholder="my_db"), F("motherduck_token", "MotherDuck token", type="password", secret=True)],
                "dbapi", upload=[".duckdb", ".db"], upload_optional=True,
                hint="Either upload a .duckdb file, or enter a MotherDuck database and token."),
    "mongodb_sql": T("MongoDB SQL Interface by MongoDB", "databases", "Mg", "#00684a",
                     [F("uri", "Connection string", type="password", secret=True, required=True, placeholder="mongodb+srv://user:pass@cluster0.mongodb.net"),
                      F("database", "Database", required=True)], "dbapi", impl="mongodb"),
    "presto": T("Presto", "databases", "Pr", "#5890ff", TRINO(8080, False), "trino", flavor="presto"),
    "starburst": T("Starburst by Starburst", "databases", "SB", "#00a7b5", TRINO(443, True), "trino", flavor="trino"),
    "dremio": T("Dremio", "databases", "Dre", "#31b48d",
                [host("dremio.example.com"), port(32010), F("username", "Username", half=True), pwd(),
                 F("token", "…or Personal access token (Dremio Cloud)", type="password", secret=True, advanced=True),
                 F("ssl", "Use TLS", type="checkbox", default=False, advanced=True)], "flight",
                hint="Arrow Flight endpoint (32010 for Dremio Software; data.dremio.cloud:443 with a PAT for Dremio Cloud)."),
    # ------------------------------------------------------------------ cloud storage
    "s3": T("Amazon S3", "cloud", "S3", "#569a31",
            [F("bucket", "Bucket", required=True, half=True), F("prefix", "Folder / prefix", placeholder="reports/2025/", half=True),
             F("region", "Region", default="ap-south-1", half=True), F("endpoint_url", "Custom endpoint (optional)", half=True, advanced=True),
             F("aws_access_key_id", "Access key ID", required=True, half=True), F("aws_secret_access_key", "Secret access key", type="password", secret=True, required=True, half=True)],
            "storage"),
    "s3_deprecated": T("Amazon S3 (deprecated)", "cloud", "S3", "#569a31", None, "storage", impl="s3"),
    "adls": T("Azure Data Lake Storage Gen2", "cloud", "ADL", "#0078d4",
              [F("account", "Storage account", required=True, half=True), F("container", "Container / file system", required=True, half=True),
               F("prefix", "Folder (optional)"), F("account_key", "Account key", type="password", secret=True),
               F("sas_token", "…or SAS token", type="password", secret=True, advanced=True),
               F("connection_string", "…or Connection string", type="password", secret=True, advanced=True)], "storage"),
    "box": T("Box", "cloud", "box", "#0061d5",
             [F("access_token", "Access token (Developer token or OAuth)", type="password", secret=True, required=True),
              F("folder_id", "Folder ID", default="0", placeholder="0 = All files")], "storage"),
    "dropbox": T("Dropbox", "cloud", "Dbx", "#0061fe",
                 [F("access_token", "Access token", type="password", secret=True, required=True), F("path", "Folder path", placeholder="/Reports")], "storage"),
    "gdrive": T("Google Drive", "cloud", "GD", "#1fa463",
                [F("folder_id", "Folder ID", required=True, placeholder="1AbC… (from the folder URL)"),
                 F("service_account_json", "Service account key (JSON)", type="textarea", secret=True, placeholder="Share the folder with the service account's e-mail"),
                 F("access_token", "…or OAuth access token", type="password", secret=True, advanced=True)], "storage",
                hint="Google Sheets in the folder are exported as Excel; CSV, Excel, JSON, Parquet, XML and PDF files are read directly."),
    "onedrive_sharepoint": T("OneDrive and SharePoint Online", "cloud", "1D", "#0364b8",
                             [F("mode", "Location", default="SharePoint site", options=["SharePoint site", "OneDrive (user)"]),
                              F("site_url", "Site URL (SharePoint)", placeholder="https://contoso.sharepoint.com/sites/Finance"),
                              F("user_principal", "User (OneDrive)", placeholder="monalisa@contoso.com"),
                              F("folder_path", "Folder path", placeholder="Shared Documents/Reports")] + GRAPH, "storage"),
    "sharepoint_lists": T("SharePoint Lists (JDBC)", "cloud", "SPL", "#038387",
                          [F("site_url", "Site URL", required=True, placeholder="https://contoso.sharepoint.com/sites/Ops")] + GRAPH, "storage",
                          hint="Reads lists through Microsoft Graph (application permission Sites.Read.All)."),
    "sharepoint_lists_deprecated": T("SharePoint Lists (deprecated)", "cloud", "SPL", "#038387", None, "storage", impl="sharepoint_lists"),
    # ------------------------------------------------------------------ apps & APIs
    "sf_data_cloud": T("Salesforce Data Cloud", "apps", "DC", "#00a1e0",
                       SF_AUTH + [F("api_version", "API version", default="62.0", advanced=True)], "api",
                       hint="Data model / lake objects via the Data Cloud Query API (ssot/queryv2)."),
    "tableau_semantics": T("Tableau Semantics", "apps", "TSm", "#e97627",
                           SF_AUTH + [F("api_version", "API version", default="62.0", advanced=True)], "api",
                           hint="Semantic models in Data 360 / Tableau Next, queried through the Semantic Query gateway (beta API)."),
    "looker": T("Looker by Google", "apps", "Lk", "#4285f4",
                [F("base_url", "Instance URL", placeholder="https://company.cloud.looker.com", required=True),
                 F("client_id", "API client ID", required=True, half=True), F("client_secret", "API client secret", type="password", secret=True, required=True, half=True)],
                "api", hint="Saved Looks become tables (API 4.0)."),
    "dbt_sl": T("dbt Semantic Layer by dbt Labs", "apps", "dbt", "#ff694b",
                [F("graphql_url", "GraphQL URL", default="https://semantic-layer.cloud.getdbt.com/api/graphql"),
                 F("environment_id", "Environment ID", required=True, half=True), F("token", "Service token", type="password", secret=True, required=True, half=True),
                 F("group_by", "Extra group-by dimension (optional)", placeholder="customer__region", advanced=True),
                 F("grain", "Time grain", default="DAY", options=["DAY", "WEEK", "MONTH", "QUARTER", "YEAR"], advanced=True)],
                "api", hint="Each metric becomes a table: metric_time × metric (+ an optional dimension)."),
    "mci": T("Marketing Cloud Intelligence", "apps", "MCI", "#032d60",
             [F("token", "API token", type="password", secret=True, required=True), F("workspace_id", "Workspace ID", required=True, half=True),
              F("days", "Days of history", default="365", half=True),
              F("measurements", "Measurements", default="Impressions,Clicks,Media Cost,Conversions"),
              F("api_url", "API base URL", default="https://api.datorama.com/v1", advanced=True)], "api",
             hint="Uses the Marketing Cloud Intelligence (Datorama) query API. Beta: verify field names in your workspace."),
    "ga4": T("Google Analytics 4 (deprecated)", "apps", "GA4", "#e37400",
             [F("property_id", "Property ID", required=True, placeholder="123456789"), SA_JSON,
              F("days", "Days of history", default="365", advanced=True)], "api",
             hint="Add the service account's e-mail as a Viewer on the GA4 property."),
    "esri": T("Esri", "apps", "Esr", "#0079c1",
              [F("url", "Feature/Map service URL", required=True, placeholder="https://services.arcgis.com/…/FeatureServer"),
               F("token", "Token (optional)", type="password", secret=True)], "api"),
    "odata": T("OData", "apps", "OD", "#e35b00",
               [F("url", "Service root URL", required=True, placeholder="https://services.odata.org/V4/Northwind/Northwind.svc"),
                F("username", "Username", half=True), pwd(), F("bearer", "…or Bearer token", type="password", secret=True, advanced=True)], "api"),
    "rest_api": T("REST API", "apps", "API", "#6b7280",
                  [F("url", "Endpoint URL", required=True, placeholder="https://api.example.com/v1/orders"),
                   F("method", "Method", default="GET", options=["GET", "POST"], half=True),
                   F("records_path", "Records path (optional)", placeholder="data.items", half=True),
                   F("headers", "Headers (JSON)", type="password", secret=True, placeholder='{"Authorization": "Bearer …"}'),
                   F("body", "Body (JSON, for POST)", type="textarea", advanced=True),
                   F("next_path", "Next-page URL path (optional)", placeholder="links.next", advanced=True),
                   F("table_name", "Table name", default="api_data", advanced=True)], "api"),
    "foundry": T("Palantir Foundry Datasets by Palantir", "apps", "PF", "#101113",
                 [F("stack_url", "Foundry URL", placeholder="https://company.palantirfoundry.com", required=True),
                  F("token", "Token", type="password", secret=True, required=True),
                  F("datasets", "Dataset RIDs (comma separated)", required=True, placeholder="ri.foundry.main.dataset.…")], "api"),
}


# ============================================================================ helpers
def _df(cursor) -> pd.DataFrame:
    cols = [d[0] for d in cursor.description]
    return pd.DataFrame.from_records(cursor.fetchall(), columns=cols)


def _q(parts, quote='"'):
    return ".".join(f"{quote}{p.replace(quote, quote * 2)}{quote}" for p in parts)


def _split(name, n=2):
    parts = name.split(".", n - 1)
    return parts if len(parts) == n else [None] * (n - len(parts)) + parts


def _objects(rows, default_schema=None):
    out = []
    for r in rows:
        schema, table, kind = (list(r) + ["table"])[:3]
        kind = str(kind or "table").lower().replace("base table", "table")
        out.append({"name": table if (not schema or schema == default_schema) else f"{schema}.{table}", "kind": kind, "detail": schema or ""})
    return out


def _bool(v, default=True):
    if v is None or v == "":
        return default
    return v is True or str(v).lower() in ("true", "1", "on", "yes")


# ============================================================================ native DB-API drivers
def _connect(type_, c):
    impl = EXTRA_TYPES[type_].get("impl", type_)
    if impl == "snowflake":
        import snowflake.connector
        return snowflake.connector.connect(account=c["account"], user=c["username"], password=c.get("password"),
                                           warehouse=c.get("warehouse") or None, role=c.get("role") or None,
                                           database=c.get("database") or None, schema=c.get("schema") or None, login_timeout=30)
    if impl == "databricks":
        from databricks import sql
        return sql.connect(server_hostname=c["server_hostname"], http_path=c["http_path"], access_token=c["access_token"])
    if impl == "athena":
        from pyathena import connect
        return connect(s3_staging_dir=c["s3_staging_dir"], region_name=c.get("region") or "ap-south-1", work_group=c.get("work_group") or None,
                       aws_access_key_id=c["aws_access_key_id"], aws_secret_access_key=c["aws_secret_access_key"], schema_name=c.get("database") or "default")
    if impl == "firebolt":
        from firebolt.client.auth import ClientCredentials
        from firebolt.db import connect
        return connect(auth=ClientCredentials(c["client_id"], c["client_secret"]), account_name=c["account_name"],
                       engine_name=c["engine_name"], database=c["database"])
    if impl == "teradata":
        import teradatasql
        return teradatasql.connect(host=c["host"], user=c["username"], password=c.get("password") or "", connect_timeout=30000)
    if impl == "vertica":
        import vertica_python
        return vertica_python.connect(host=c["host"], port=int(c.get("port") or 5433), user=c["username"], password=c.get("password") or "",
                                      database=c["database"], connection_timeout=30)
    if impl == "exasol":
        import pyexasol
        return pyexasol.connect(dsn=f"{c['host']}:{c.get('port') or 8563}", user=c["username"], password=c.get("password") or "",
                                socket_timeout=60, websocket_sslopt={"cert_reqs": 0})
    if impl == "duckdb":
        import duckdb
        if c.get("_file"):
            return duckdb.connect(c["_file"], read_only=True)
        tok = c.get("motherduck_token")
        return duckdb.connect(f"md:{c.get('database') or ''}" + (f"?motherduck_token={tok}" if tok else ""))
    raise ValueError(type_)


def _hs2(c):
    from impala.dbapi import connect
    return connect(host=c["host"], port=int(c.get("port") or 10000), user=c.get("username") or None, password=c.get("password") or None,
                   database=c.get("database") or "default", auth_mechanism=c.get("auth_mechanism") or "PLAIN",
                   use_ssl=_bool(c.get("ssl"), False), use_http_transport=_bool(c.get("use_http_transport"), False),
                   http_path=c.get("http_path") or "", timeout=60)


def _bq(c):
    from google.cloud import bigquery
    from google.oauth2 import service_account
    info = json.loads(c["service_account_json"])
    creds = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return bigquery.Client(project=c.get("project") or info.get("project_id"), credentials=creds)


def _clickhouse(c):
    import clickhouse_connect
    return clickhouse_connect.get_client(host=c["host"], port=int(c.get("port") or 8443), username=c.get("username") or "default",
                                         password=c.get("password") or "", database=c.get("database") or "default",
                                         secure=_bool(c.get("ssl")), connect_timeout=30)


def _mongo(c):
    from pymongo import MongoClient
    return MongoClient(c["uri"], serverSelectionTimeoutMS=20000)[c["database"]]


def _with_duckdb_file(c, files):
    if files:
        import hashlib
        import tempfile
        name, data = files[0]
        p = os.path.join(tempfile.gettempdir(), f"ie_{hashlib.md5(data).hexdigest()}.duckdb")
        if not os.path.exists(p):
            with open(p, "wb") as fh:
                fh.write(data)
        return {**c, "_file": p}
    if not c.get("database") and not c.get("motherduck_token"):
        raise ValueError("Upload a .duckdb file, or enter a MotherDuck database and token.")
    return c


def dbapi_objects(type_, c, files):
    impl = EXTRA_TYPES[type_].get("impl", type_)
    if impl == "bigquery":
        client = _bq(c)
        datasets = [c["dataset"]] if c.get("dataset") else [d.dataset_id for d in client.list_datasets()]
        out = []
        for ds in datasets[:50]:
            for t in client.list_tables(ds):
                out.append({"name": f"{ds}.{t.table_id}", "kind": (t.table_type or "table").lower(), "detail": ds})
        return out, {"project": client.project}
    if impl == "clickhouse":
        cl = _clickhouse(c)
        res = cl.query("SELECT database, name, engine FROM system.tables WHERE database NOT IN ('system','INFORMATION_SCHEMA','information_schema') ORDER BY 1, 2")
        return [{"name": f"{d}.{n}", "kind": "view" if "View" in e else "table", "detail": e} for d, n, e in res.result_rows], {"server_version": cl.server_version}
    if impl == "mongodb":
        dbh = _mongo(c)
        return [{"name": n, "kind": "collection", "detail": c["database"]} for n in sorted(dbh.list_collection_names())], {}
    if impl in ("impala", "cloudera", "spark_sql", "kyvos", "atscale") or EXTRA_TYPES[type_]["family"] == "hs2":
        conn = _hs2(c)
        cur = conn.cursor()
        dbn = c.get("database") or "default"
        cur.execute(f"SHOW TABLES IN `{dbn}`")
        rows = cur.fetchall()
        conn.close()
        # Impala/Hive return (name,); Spark returns (database, tableName, isTemporary)
        return [{"name": f"{dbn}.{r[1] if len(r) >= 2 else r[0]}", "kind": "table", "detail": dbn} for r in rows], {}
    if impl == "duckdb":
        c = _with_duckdb_file(c, files)
    conn = _connect(type_, c)
    try:
        cur = conn.cursor()
        if impl == "snowflake":
            cur.execute("SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_schema <> 'INFORMATION_SCHEMA'"
                        + (f" AND table_schema = '{c['schema'].upper()}'" if c.get("schema") else "") + " ORDER BY 1, 2")
        elif impl == "databricks":
            cat = c.get("catalog") or "hive_metastore"
            try:
                cur.execute(f"SELECT table_schema, table_name, table_type FROM `{cat}`.information_schema.tables WHERE table_schema <> 'information_schema'"
                            + (f" AND table_schema = '{c['schema']}'" if c.get("schema") else "") + " ORDER BY 1, 2 LIMIT 2000")
            except Exception:  # noqa: BLE001 — hive_metastore has no information_schema
                cur.tables(catalog_name=cat, schema_name=c.get("schema") or None)
                return [{"name": f"{r[1]}.{r[2]}", "kind": str(r[3]).lower(), "detail": r[1]} for r in cur.fetchall()][:2000], {}
        elif impl == "athena":
            cur.execute(f"SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_schema = '{c.get('database') or 'default'}'")
        elif impl == "firebolt":
            cur.execute("SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_schema NOT IN ('information_schema')")
        elif impl == "teradata":
            cur.execute("SELECT DatabaseName, TableName, CASE TableKind WHEN 'V' THEN 'view' ELSE 'table' END FROM DBC.TablesV "
                        "WHERE TableKind IN ('T','V','O') AND DatabaseName = ? ORDER BY 2", [c["database"]])
        elif impl == "vertica":
            cur.execute("SELECT table_schema, table_name, 'table' FROM v_catalog.tables WHERE NOT is_system_table "
                        "UNION ALL SELECT table_schema, table_name, 'view' FROM v_catalog.views ORDER BY 1, 2")
        elif impl == "exasol":
            st = conn.execute("SELECT TABLE_SCHEMA, TABLE_NAME, 'table' FROM EXA_ALL_TABLES UNION ALL "
                              "SELECT VIEW_SCHEMA, VIEW_NAME, 'view' FROM EXA_ALL_VIEWS ORDER BY 1, 2")
            return _objects(st.fetchall()), {}
        elif impl == "duckdb":
            cur.execute("SELECT table_schema, table_name, table_type FROM information_schema.tables "
                        "WHERE table_schema NOT IN ('information_schema','pg_catalog') ORDER BY 1, 2")
        rows = cur.fetchall()
        default = {"duckdb": "main", "firebolt": "public"}.get(impl)
        return _objects(rows, default), {}
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def dbapi_load(type_, c, objects, files, limit=None):
    limit = limit or ROW_LIMIT
    impl = EXTRA_TYPES[type_].get("impl", type_)
    names = [o if isinstance(o, str) else o["name"] for o in objects]
    frames, warns = [], []
    label = c.get("database") or c.get("project") or c.get("catalog") or EXTRA_TYPES[type_]["label"]
    if impl == "bigquery":
        client = _bq(c)
        for n in names:
            try:
                df = client.list_rows(f"{client.project}.{n}", max_results=limit).to_dataframe()
                frames.append((n, df, label, "table"))
            except Exception as e:  # noqa: BLE001
                warns.append(f"'{n}' skipped: {e}")
        return frames, warns
    if impl == "clickhouse":
        cl = _clickhouse(c)
        for n in names:
            d, t = _split(n)
            try:
                frames.append((n, cl.query_df(f"SELECT * FROM {_q([d, t], '`')} LIMIT {int(limit)}"), label, "table"))
            except Exception as e:  # noqa: BLE001
                warns.append(f"'{n}' skipped: {e}")
        return frames, warns
    if impl == "mongodb":
        dbh = _mongo(c)
        for n in names:
            docs = list(dbh[n].find({}, limit=limit))
            for d in docs:
                d["_id"] = str(d.get("_id"))
            frames.append((n, pd.json_normalize(docs, max_level=1) if docs else pd.DataFrame(), label, "collection"))
        return frames, warns
    hs2 = EXTRA_TYPES[type_]["family"] == "hs2"
    if impl == "duckdb":
        c = _with_duckdb_file(c, files)
    conn = _hs2(c) if hs2 else _connect(type_, c)
    try:
        for n in names:
            try:
                if impl == "teradata":
                    d, t = _split(n)
                    sql = f"SELECT TOP {int(limit)} * FROM {_q([d or c['database'], t])}"
                elif impl == "databricks":
                    s, t = _split(n)
                    sql = f"SELECT * FROM {_q([c.get('catalog') or 'hive_metastore', s or 'default', t], '`')} LIMIT {int(limit)}"
                elif hs2:
                    s, t = _split(n)
                    sql = f"SELECT * FROM {_q([s or c.get('database') or 'default', t], '`')} LIMIT {int(limit)}"
                else:
                    s, t = _split(n)
                    s = s or {"athena": c.get("database") or "default", "duckdb": None, "firebolt": None}.get(impl, c.get("schema") or None)
                    sql = f"SELECT * FROM {_q([s, t] if s else [t])} LIMIT {int(limit)}"
                if impl == "exasol":
                    df = conn.export_to_pandas(sql)
                elif impl == "snowflake":
                    cur = conn.cursor()
                    cur.execute(sql)
                    df = cur.fetch_pandas_all()
                elif impl == "databricks":
                    cur = conn.cursor()
                    cur.execute(sql)
                    df = cur.fetchall_arrow().to_pandas()
                elif impl == "duckdb":
                    df = conn.execute(sql).df()
                else:
                    cur = conn.cursor()
                    cur.execute(sql)
                    df = _df(cur)
                if hs2:
                    df.columns = [str(col).split(".", 1)[-1] for col in df.columns]  # hive prefixes "table.col"
                frames.append((n, df, label, "table"))
            except Exception as e:  # noqa: BLE001
                warns.append(f"'{n}' skipped: {e}")
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return frames, warns


# ============================================================================ Presto / Trino / Starburst (HTTP protocol)
def _trino(c, sql, flavor, max_rows=ROW_LIMIT):
    scheme = "https" if _bool(c.get("ssl"), flavor != "presto") else "http"
    base = f"{scheme}://{c['host']}:{c.get('port') or (443 if scheme == 'https' else 8080)}"
    p = "X-Presto" if flavor == "presto" else "X-Trino"
    h = {f"{p}-User": c["username"], f"{p}-Source": "insight-engine"}
    if c.get("catalog"):
        h[f"{p}-Catalog"] = c["catalog"]
    if c.get("schema"):
        h[f"{p}-Schema"] = c["schema"]
    auth = (c["username"], c["password"]) if c.get("password") else None
    with httpx.Client(timeout=120, auth=auth, follow_redirects=True) as cl:
        r = cl.post(base + "/v1/statement", content=sql.encode(), headers=h)
        r.raise_for_status()
        cols, rows = None, []
        while True:
            j = r.json()
            if j.get("error"):
                raise ValueError(j["error"].get("message", "query failed"))
            if j.get("columns") and cols is None:
                cols = [col["name"] for col in j["columns"]]
            rows += j.get("data") or []
            nxt = j.get("nextUri")
            if not nxt:
                break
            if len(rows) >= max_rows:
                cl.delete(nxt, headers=h)
                break
            time.sleep(0.05 if j.get("data") else 0.2)
            r = cl.get(nxt, headers=h)
            r.raise_for_status()
    return pd.DataFrame(rows[:max_rows], columns=cols or [])


def trino_objects(type_, c, files):
    flavor = EXTRA_TYPES[type_]["flavor"]
    where = f" AND table_schema = '{c['schema']}'" if c.get("schema") else ""
    df = _trino(c, f"SELECT table_schema, table_name, table_type FROM \"{c['catalog']}\".information_schema.tables "
                   f"WHERE table_schema <> 'information_schema'{where} ORDER BY 1, 2", flavor, 5000)
    return _objects(df.itertuples(index=False, name=None)), {}


def trino_load(type_, c, objects, files, limit=None):
    flavor = EXTRA_TYPES[type_]["flavor"]
    frames, warns = [], []
    for o in objects:
        n = o if isinstance(o, str) else o["name"]
        s, t = _split(n)
        try:
            df = _trino(c, f"SELECT * FROM {_q([c['catalog'], s or c.get('schema') or 'default', t])} LIMIT {int(limit or ROW_LIMIT)}", flavor, limit or ROW_LIMIT)
            frames.append((n, df, c["catalog"], "table"))
        except Exception as e:  # noqa: BLE001
            warns.append(f"'{n}' skipped: {e}")
    return frames, warns


# ============================================================================ Dremio (Arrow Flight)
def _dremio(c, sql):
    from pyarrow import flight
    loc = f"grpc+{'tls' if _bool(c.get('ssl'), False) else 'tcp'}://{c['host']}:{c.get('port') or 32010}"
    client = flight.FlightClient(loc)
    if c.get("token"):
        hdr = (b"authorization", f"Bearer {c['token']}".encode())
    else:
        hdr = client.authenticate_basic_token(c["username"], c.get("password") or "")
    opts = flight.FlightCallOptions(headers=[hdr], timeout=120)
    info = client.get_flight_info(flight.FlightDescriptor.for_command(sql), opts)
    return client.do_get(info.endpoints[0].ticket, opts).read_pandas()


def flight_objects(type_, c, files):
    df = _dremio(c, "SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE FROM INFORMATION_SCHEMA.\"TABLES\" "
                    "WHERE TABLE_SCHEMA NOT IN ('INFORMATION_SCHEMA','sys') AND TABLE_SCHEMA NOT LIKE 'sys.%'")
    return _objects(df.itertuples(index=False, name=None)), {}


def flight_load(type_, c, objects, files, limit=None):
    frames, warns = [], []
    for o in objects:
        n = o if isinstance(o, str) else o["name"]
        s, t = n.rsplit(".", 1) if "." in n else (None, n)
        try:
            path = ".".join(f'"{p}"' for p in (s.split(".") if s else [])) + ("." if s else "") + f'"{t}"'
            frames.append((n, _dremio(c, f"SELECT * FROM {path} LIMIT {int(limit or ROW_LIMIT)}"), "Dremio", "table"))
        except Exception as e:  # noqa: BLE001
            warns.append(f"'{n}' skipped: {e}")
    return frames, warns


# ============================================================================ cloud storage
def _graph_token(c):
    r = httpx.post(f"https://login.microsoftonline.com/{c['tenant_id']}/oauth2/v2.0/token", data={
        "grant_type": "client_credentials", "client_id": c["client_id"], "client_secret": c["client_secret"],
        "scope": "https://graph.microsoft.com/.default"}, timeout=30)
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _graph_site(c, h):
    m = re.match(r"https://([^/]+)(/sites/[^/]+|/teams/[^/]+)?", (c.get("site_url") or "").rstrip("/"))
    if not m:
        raise ValueError("Site URL should look like https://contoso.sharepoint.com/sites/Finance")
    r = httpx.get(f"https://graph.microsoft.com/v1.0/sites/{m.group(1)}:{m.group(2) or ''}", headers=h, timeout=30)
    r.raise_for_status()
    return r.json()["id"]


def _supported(name):
    return os.path.splitext(name)[1].lower() in FILE_EXT


def storage_files(type_, c, only: set | None = None) -> list[tuple[str, bytes]]:
    """Returns [(filename, bytes)] for every supported file in the configured location (or only the named ones)."""
    impl = EXTRA_TYPES[type_].get("impl", type_)
    out = []
    want = lambda n: _supported(n) and (only is None or n in only)  # noqa: E731
    if impl == "s3":
        import boto3
        s3 = boto3.client("s3", region_name=c.get("region") or None, endpoint_url=c.get("endpoint_url") or None,
                          aws_access_key_id=c["aws_access_key_id"], aws_secret_access_key=c["aws_secret_access_key"])
        keys = []
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=c["bucket"], Prefix=c.get("prefix") or ""):
            keys += [o["Key"] for o in page.get("Contents", []) if want(o["Key"])]
            if len(keys) > 300:
                break
        if only is None:
            return [(k, b"") for k in keys]
        return [(k, s3.get_object(Bucket=c["bucket"], Key=k)["Body"].read()) for k in keys]
    if impl == "adls":
        from azure.storage.blob import BlobServiceClient
        if c.get("connection_string"):
            svc = BlobServiceClient.from_connection_string(c["connection_string"])
        else:
            svc = BlobServiceClient(f"https://{c['account']}.blob.core.windows.net", credential=c.get("account_key") or c.get("sas_token"))
        cont = svc.get_container_client(c["container"])
        names = [b.name for b in cont.list_blobs(name_starts_with=c.get("prefix") or None) if want(b.name)][:300]
        if only is None:
            return [(n, b"") for n in names]
        return [(n, cont.download_blob(n).readall()) for n in names]
    if impl == "box":
        h = {"Authorization": f"Bearer {c['access_token']}"}
        r = httpx.get(f"https://api.box.com/2.0/folders/{c.get('folder_id') or '0'}/items", params={"fields": "id,name,type", "limit": 1000}, headers=h, timeout=30)
        r.raise_for_status()
        items = [(e["name"], e["id"]) for e in r.json().get("entries", []) if e["type"] == "file" and want(e["name"])]
        if only is None:
            return [(n, b"") for n, _ in items]
        return [(n, httpx.get(f"https://api.box.com/2.0/files/{i}/content", headers=h, timeout=120, follow_redirects=True).content) for n, i in items]
    if impl == "dropbox":
        h = {"Authorization": f"Bearer {c['access_token']}"}
        path = (c.get("path") or "").rstrip("/")
        r = httpx.post("https://api.dropboxapi.com/2/files/list_folder", json={"path": path if path not in ("/",) else ""}, headers=h, timeout=30)
        r.raise_for_status()
        items = [(e["name"], e["path_lower"]) for e in r.json().get("entries", []) if e[".tag"] == "file" and want(e["name"])]
        if only is None:
            return [(n, b"") for n, _ in items]
        return [(n, httpx.post("https://content.dropboxapi.com/2/files/download", headers={**h, "Dropbox-API-Arg": json.dumps({"path": p})}, timeout=120).content)
                for n, p in items]
    if impl == "gdrive":
        if c.get("service_account_json"):
            from google.auth.transport.requests import Request
            from google.oauth2 import service_account
            cr = service_account.Credentials.from_service_account_info(json.loads(c["service_account_json"]),
                                                                       scopes=["https://www.googleapis.com/auth/drive.readonly"])
            cr.refresh(Request())
            tok = cr.token
        elif c.get("access_token"):
            tok = c["access_token"]
        else:
            raise ValueError("Paste a service account key (JSON) or an OAuth access token.")
        h = {"Authorization": f"Bearer {tok}"}
        r = httpx.get("https://www.googleapis.com/drive/v3/files", headers=h, timeout=30, params={
            "q": f"'{c['folder_id']}' in parents and trashed = false", "fields": "files(id,name,mimeType)", "pageSize": 1000,
            "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})
        r.raise_for_status()
        items = []
        for f in r.json().get("files", []):
            if f["mimeType"] == "application/vnd.google-apps.spreadsheet":
                items.append((f["name"] + ".xlsx", f["id"], True))
            elif _supported(f["name"]):
                items.append((f["name"], f["id"], False))
        items = [i for i in items if only is None or i[0] in only]
        if only is None:
            return [(n, b"") for n, _, _ in items]
        xl = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return [(n, httpx.get(f"https://www.googleapis.com/drive/v3/files/{i}/export" if g else f"https://www.googleapis.com/drive/v3/files/{i}",
                              params={"mimeType": xl} if g else {"alt": "media", "supportsAllDrives": "true"}, headers=h, timeout=120, follow_redirects=True).content)
                for n, i, g in items]
    if impl == "onedrive_sharepoint":
        h = _graph_token(c)
        folder = re.sub(r"^/?(Shared Documents|Documents)/?", "", (c.get("folder_path") or "").strip("/"))
        if (c.get("mode") or "").startswith("OneDrive"):
            root = f"https://graph.microsoft.com/v1.0/users/{c['user_principal']}/drive/root"
        else:
            root = f"https://graph.microsoft.com/v1.0/sites/{_graph_site(c, h)}/drive/root"
        r = httpx.get(root + (f":/{folder}:" if folder else "") + "/children", headers=h, timeout=30)
        r.raise_for_status()
        items = [(it["name"], it.get("@microsoft.graph.downloadUrl")) for it in r.json().get("value", []) if "file" in it and want(it["name"])]
        if only is None:
            return [(n, b"") for n, _ in items]
        return [(n, httpx.get(u, timeout=120, follow_redirects=True).content) for n, u in items]
    raise ValueError(type_)


def _sp_lists(c):
    h = _graph_token(c)
    site = _graph_site(c, h)
    r = httpx.get(f"https://graph.microsoft.com/v1.0/sites/{site}/lists", headers=h, timeout=30)
    r.raise_for_status()
    return h, site, [l for l in r.json().get("value", []) if not (l.get("list") or {}).get("hidden")]


def storage_objects(type_, c, files):
    impl = EXTRA_TYPES[type_].get("impl", type_)
    if impl == "sharepoint_lists":
        _, _, lists = _sp_lists(c)
        return [{"name": l["displayName"], "kind": (l.get("list") or {}).get("template", "list"), "detail": l.get("description") or "",
                 "ref": {"list_id": l["id"]}} for l in lists], {}
    fl = storage_files(type_, c)
    if not fl:
        raise ValueError("Connected, but no CSV, Excel, JSON, Parquet, XML or PDF files were found there.")
    return [{"name": n, "kind": "file", "detail": os.path.splitext(n)[1].lstrip(".").upper()} for n, _ in fl], {}


def storage_load(type_, c, objects, files, limit=None):
    from .sources import parse_file
    impl = EXTRA_TYPES[type_].get("impl", type_)
    frames, warns = [], []
    if impl == "sharepoint_lists":
        h, site, lists = _sp_lists(c)
        by_name = {l["displayName"]: l["id"] for l in lists}
        for o in objects:
            n = o if isinstance(o, str) else o["name"]
            lid = ((o.get("ref") or {}).get("list_id") if isinstance(o, dict) else None) or by_name.get(n)
            url, rows = f"https://graph.microsoft.com/v1.0/sites/{site}/lists/{lid}/items?expand=fields&$top=999", []
            while url and len(rows) < (limit or ROW_LIMIT):
                r = httpx.get(url, headers=h, timeout=60)
                r.raise_for_status()
                j = r.json()
                rows += [{k: v for k, v in it.get("fields", {}).items() if not k.startswith("@") and k not in ("_UIVersionString", "ContentType", "Edit", "LinkTitle", "LinkTitleNoMenu", "ItemChildCount", "FolderChildCount", "_ComplianceFlags", "_ComplianceTag", "_ComplianceTagWrittenTime", "_ComplianceTagUserId", "AppAuthorLookupId", "AppEditorLookupId")}
                         for it in j.get("value", [])]
                url = j.get("@odata.nextLink")
            frames.append((n, pd.DataFrame(rows), "SharePoint Lists", "list"))
        return frames, warns
    names = {o if isinstance(o, str) else o["name"] for o in objects}
    for fn, data in storage_files(type_, c, only=names):
        try:
            for tname, df, kind in parse_file(fn, data):
                frames.append((tname, df.head(limit or ROW_LIMIT), os.path.dirname(fn) or EXTRA_TYPES[type_]["label"], kind))
        except Exception as e:  # noqa: BLE001
            warns.append(f"Skipped '{fn}': {e}")
    return frames, warns


# ============================================================================ REST / GraphQL apps
def _sf_session(c):
    from simple_salesforce import Salesforce
    if c.get("instance_url") and c.get("access_token"):
        sf = Salesforce(instance_url=c["instance_url"], session_id=c["access_token"])
    else:
        sf = Salesforce(username=c["username"], password=c["password"], security_token=c.get("security_token") or "", domain=c.get("domain") or "login")
    return f"https://{sf.sf_instance}", {"Authorization": f"Bearer {sf.session_id}", "Content-Type": "application/json"}


def _dc_query(base, h, ver, sql, limit):
    r = httpx.post(f"{base}/services/data/v{ver}/ssot/queryv2", headers=h, json={"sql": sql}, timeout=180)
    r.raise_for_status()
    j = r.json()
    meta = j.get("metadata") or {}
    cols = [k for k, _ in sorted(meta.items(), key=lambda kv: kv[1].get("placeInOrder", 0))]
    rows = list(j.get("data") or [])
    while not j.get("done", True) and j.get("nextBatchId") and len(rows) < limit:
        r = httpx.get(f"{base}/services/data/v{ver}/ssot/queryv2/{j['nextBatchId']}", headers=h, timeout=180)
        r.raise_for_status()
        j = r.json()
        rows += j.get("data") or []
    df = pd.DataFrame(rows[:limit])
    if cols and df.shape[1] == len(cols):
        df.columns = cols
    return df


def _items(j, *keys):
    for k in keys:
        if isinstance(j, dict) and isinstance(j.get(k), list):
            return j[k]
    return j if isinstance(j, list) else []


def api_objects(type_, c, files):
    if type_ == "sf_data_cloud":
        base, h = _sf_session(c)
        r = httpx.get(f"{base}/services/data/v{c.get('api_version') or '62.0'}/ssot/metadata", headers=h, timeout=60)
        r.raise_for_status()
        out = [{"name": m["name"], "kind": (m.get("category") or "object").lower(), "detail": m.get("displayName") or ""}
               for m in _items(r.json(), "metadata") if m.get("name")]
        return sorted(out, key=lambda o: o["name"]), {}
    if type_ == "tableau_semantics":
        base, h = _sf_session(c)
        ver = c.get("api_version") or "62.0"
        r = httpx.get(f"{base}/services/data/v{ver}/ssot/semantic/models", headers=h, timeout=60)
        r.raise_for_status()
        out = []
        for m in _items(r.json(), "items", "semanticModels", "models"):
            api = m.get("apiName") or m.get("developerName") or m.get("name")
            d = httpx.get(f"{base}/services/data/v{ver}/ssot/semantic/models/{api}", headers=h, timeout=60)
            sdos = _items(d.json(), "semanticDataObjects", "dataObjects") if d.status_code == 200 else []
            for s in sdos:
                fields = [f.get("apiName") for f in (s.get("semanticDimensions") or []) + (s.get("semanticMeasurements") or []) if f.get("apiName")]
                out.append({"name": f"{m.get('label') or api} / {s.get('label') or s.get('apiName')}", "kind": "semantic object",
                            "detail": f"{len(fields)} fields", "ref": {"model": api, "sdo": s.get("apiName"), "fields": fields[:60],
                                                                      "data_object": s.get("dataObjectName")}})
        return out, {}
    if type_ == "looker":
        base, h = _looker(c)
        r = httpx.get(f"{base}/api/4.0/looks", params={"fields": "id,title,folder(name)"}, headers=h, timeout=60)
        r.raise_for_status()
        return [{"name": f"{l['title']} (look {l['id']})", "kind": "look", "detail": (l.get("folder") or {}).get("name", ""), "ref": {"look_id": l["id"]}}
                for l in r.json()], {}
    if type_ == "dbt_sl":
        j = _dbt(c, "{ metrics(environmentId: %s) { name description type } }" % int(c["environment_id"]))
        return [{"name": m["name"], "kind": (m.get("type") or "metric").lower(), "detail": m.get("description") or ""} for m in j["metrics"]], {}
    if type_ == "mci":
        return [{"name": f"Performance by {d}", "kind": "report", "detail": d, "ref": {"dims": [d]}}
                for d in ("Day", "Campaign", "Data Source", "Media Buy", "Creative")], {}
    if type_ == "ga4":
        return [{"name": n, "kind": "report", "detail": ", ".join(r["dimensions"])} for n, r in GA4_REPORTS.items()], {}
    if type_ == "esri":
        r = httpx.get(c["url"].rstrip("/"), params={"f": "json", **({"token": c["token"]} if c.get("token") else {})}, timeout=60)
        r.raise_for_status()
        j = r.json()
        if j.get("error"):
            raise ValueError(j["error"].get("message"))
        if "layers" not in j and "fields" in j:  # URL points at a single layer
            return [{"name": j.get("name", "layer"), "kind": "layer", "detail": j.get("geometryType", ""), "ref": {"url": c["url"].rstrip("/")}}], {}
        return [{"name": l["name"], "kind": k, "detail": l.get("geometryType") or "", "ref": {"url": f"{c['url'].rstrip('/')}/{l['id']}"}}
                for k in ("layers", "tables") for l in j.get(k, [])], {}
    if type_ == "odata":
        h, auth = _odata_auth(c)
        r = httpx.get(c["url"].rstrip("/") + "/", headers={**h, "Accept": "application/json"}, auth=auth, timeout=60, follow_redirects=True)
        r.raise_for_status()
        j = r.json()
        sets = [v for v in j.get("value", []) if v.get("kind", "EntitySet") == "EntitySet"] if "value" in j else \
            [{"name": n, "url": n} for n in (j.get("d", {}).get("EntitySets") or [])]
        return [{"name": s["name"], "kind": "entity set", "detail": "", "ref": {"path": s.get("url", s["name"])}} for s in sets], {}
    if type_ == "rest_api":
        df = _rest(c, 50)
        return [{"name": c.get("table_name") or "api_data", "kind": "endpoint", "detail": f"{df.shape[1]} fields"}], {}
    if type_ == "foundry":
        h = {"Authorization": f"Bearer {c['token']}"}
        out = []
        for rid in [x.strip() for x in c["datasets"].split(",") if x.strip()]:
            r = httpx.get(f"{c['stack_url'].rstrip('/')}/api/v1/datasets/{rid}", headers=h, timeout=60)
            r.raise_for_status()
            out.append({"name": r.json().get("name") or rid, "kind": "dataset", "detail": rid, "ref": {"rid": rid}})
        return out, {}
    raise ValueError(type_)


def api_load(type_, c, objects, files, limit=None):
    limit = limit or ROW_LIMIT
    frames, warns = [], []
    refs = [(o if isinstance(o, str) else o["name"], {} if isinstance(o, str) else (o.get("ref") or {})) for o in objects]
    try:
        if type_ == "sf_data_cloud":
            base, h = _sf_session(c)
            for n, _ in refs:
                frames.append((n, _dc_query(base, h, c.get("api_version") or "62.0", f"SELECT * FROM {n} LIMIT {int(limit)}", limit), "Data Cloud", "object"))
        elif type_ == "tableau_semantics":
            base, h = _sf_session(c)
            ver = c.get("api_version") or "62.0"
            for n, ref in refs:
                body = {"semanticModelApiName": ref.get("model"),
                        "structuredSemanticQuery": {"fields": [{"name": f, "table_name": ref.get("sdo")} for f in ref.get("fields", [])],
                                                    "options": {"detailed_rows": True}, "limit_options": {"limit": int(min(limit, 100000))}}}
                r = httpx.post(f"{base}/services/data/v{ver}/semantic-engine/gateway", headers=h, json=body, timeout=180)
                if r.status_code == 200:
                    j = r.json()
                    rows = _items(j, "data", "rows", "results")
                    cols = [col.get("name") if isinstance(col, dict) else col for col in _items(j, "columns", "metadata", "fields")]
                    df = pd.DataFrame(rows, columns=cols if rows and isinstance(rows[0], list) and len(cols) == len(rows[0]) else None)
                elif ref.get("data_object"):
                    warns.append(f"'{n}': semantic gateway returned {r.status_code}; read the underlying Data Cloud object instead.")
                    df = _dc_query(base, h, ver, f"SELECT * FROM {ref['data_object']} LIMIT {int(limit)}", limit)
                else:
                    r.raise_for_status()
                frames.append((n, df, "Tableau Semantics", "semantic object"))
        elif type_ == "looker":
            base, h = _looker(c)
            for n, ref in refs:
                r = httpx.get(f"{base}/api/4.0/looks/{ref['look_id']}/run/json", params={"limit": int(min(limit, 50000))}, headers=h, timeout=300)
                r.raise_for_status()
                frames.append((n, pd.DataFrame(r.json()), "Looker", "look"))
        elif type_ == "dbt_sl":
            env = int(c["environment_id"])
            grain = c.get("grain") or "DAY"
            for n, _ in refs:
                gb = f'{{name: "metric_time", grain: {grain}}}' + (f', {{name: "{c["group_by"]}"}}' if c.get("group_by") else "")
                qid = _dbt(c, 'mutation { createQuery(environmentId: %d, metrics: [{name: "%s"}], groupBy: [%s]) { queryId } }' % (env, n, gb))["createQuery"]["queryId"]
                for _ in range(120):
                    res = _dbt(c, '{ query(environmentId: %d, queryId: "%s") { status error arrowResult } }' % (env, qid))["query"]
                    if res["status"] in ("SUCCESSFUL", "FAILED"):
                        break
                    time.sleep(1)
                if res["status"] != "SUCCESSFUL":
                    raise ValueError(res.get("error") or "dbt query did not finish")
                import pyarrow as pa
                df = pa.ipc.open_stream(base64.b64decode(res["arrowResult"])).read_pandas()
                frames.append((n, df, "dbt Semantic Layer", "metric"))
        elif type_ == "mci":
            days = int(c.get("days") or 365)
            meas = [{"name": m.strip()} for m in (c.get("measurements") or "").split(",") if m.strip()]
            for n, ref in refs:
                end = pd.Timestamp.today().normalize()
                body = {"brandId": str(c["workspace_id"]), "dateRange": "CUSTOM", "startDate": str((end - pd.Timedelta(days=days)).date()),
                        "endDate": str(end.date()), "measurements": meas, "dimensions": ref.get("dims") or ["Day"],
                        "groupDimensionFilters": [], "stringDimensionFilters": [], "stringDimensionFiltersOperator": "AND",
                        "numberDimensionsFilters": [], "numberMeasurementsFilters": []}
                r = httpx.post(f"{(c.get('api_url') or 'https://api.datorama.com/v1').rstrip('/')}/query", headers={"Authorization": c["token"]}, json=body, timeout=180)
                r.raise_for_status()
                qr = r.json().get("queryResponseData") or r.json()
                frames.append((n, pd.DataFrame(qr.get("rows", []), columns=qr.get("headers")), "Marketing Cloud Intelligence", "report"))
        elif type_ == "ga4":
            from google.auth.transport.requests import Request
            from google.oauth2 import service_account
            cr = service_account.Credentials.from_service_account_info(json.loads(c["service_account_json"]),
                                                                       scopes=["https://www.googleapis.com/auth/analytics.readonly"])
            cr.refresh(Request())
            for n, _ in refs:
                rep = GA4_REPORTS[n]
                body = {"dateRanges": [{"startDate": f"{int(c.get('days') or 365)}daysAgo", "endDate": "today"}],
                        "dimensions": [{"name": d} for d in rep["dimensions"]], "metrics": [{"name": m} for m in rep["metrics"]], "limit": int(min(limit, 100000))}
                r = httpx.post(f"https://analyticsdata.googleapis.com/v1beta/properties/{c['property_id']}:runReport",
                               headers={"Authorization": f"Bearer {cr.token}"}, json=body, timeout=180)
                r.raise_for_status()
                j = r.json()
                cols = [d["name"] for d in j.get("dimensionHeaders", [])] + [m["name"] for m in j.get("metricHeaders", [])]
                rows = [[v["value"] for v in row.get("dimensionValues", [])] + [v["value"] for v in row.get("metricValues", [])] for row in j.get("rows", [])]
                df = pd.DataFrame(rows, columns=cols)
                if "date" in df:
                    df["date"] = pd.to_datetime(df["date"], format="%Y%m%d")
                frames.append((n, df, "Google Analytics 4", "report"))
        elif type_ == "esri":
            for n, ref in refs:
                rows, offset = [], 0
                fields = {}
                while len(rows) < limit:
                    r = httpx.get(ref["url"] + "/query", timeout=120, params={"where": "1=1", "outFields": "*", "returnGeometry": "false", "f": "json",
                                                                               "resultOffset": offset, "resultRecordCount": 2000, **({"token": c["token"]} if c.get("token") else {})})
                    r.raise_for_status()
                    j = r.json()
                    if j.get("error"):
                        raise ValueError(j["error"].get("message"))
                    fields = {f["name"]: f.get("type") for f in j.get("fields", [])} or fields
                    feats = [f["attributes"] for f in j.get("features", [])]
                    rows += feats
                    offset += len(feats)
                    if not j.get("exceededTransferLimit") or not feats:
                        break
                df = pd.DataFrame(rows[:limit])
                for col, t in fields.items():
                    if t == "esriFieldTypeDate" and col in df:
                        df[col] = pd.to_datetime(df[col], unit="ms", errors="coerce")
                frames.append((n, df, "Esri", "layer"))
        elif type_ == "odata":
            h, auth = _odata_auth(c)
            for n, ref in refs:
                url = f"{c['url'].rstrip('/')}/{ref.get('path') or n}"
                params = {"$top": int(min(limit, 100000)), "$format": "json"}
                rows = []
                while url and len(rows) < limit:
                    r = httpx.get(url, params=params, headers={**h, "Accept": "application/json"}, auth=auth, timeout=120, follow_redirects=True)
                    r.raise_for_status()
                    j = r.json()
                    batch = j.get("value") if "value" in j else (j.get("d", {}).get("results") if isinstance(j.get("d"), dict) else j.get("d", []))
                    rows += batch or []
                    url = j.get("@odata.nextLink") or (j.get("d", {}).get("__next") if isinstance(j.get("d"), dict) else None)
                    params = None
                df = pd.json_normalize(rows[:limit], max_level=0)
                df = df[[col for col in df.columns if not str(col).startswith(("__", "@odata"))]]
                df = df[[col for col in df.columns if not df[col].map(lambda v: isinstance(v, (dict, list))).any()]]
                frames.append((n, df, "OData", "entity set"))
        elif type_ == "rest_api":
            frames.append((c.get("table_name") or "api_data", _rest(c, limit), "REST API", "endpoint"))
        elif type_ == "foundry":
            h = {"Authorization": f"Bearer {c['token']}"}
            for n, ref in refs:
                r = httpx.get(f"{c['stack_url'].rstrip('/')}/api/v1/datasets/{ref['rid']}/readTable", params={"format": "CSV"}, headers=h, timeout=300)
                r.raise_for_status()
                frames.append((n, pd.read_csv(io.BytesIO(r.content), nrows=limit), "Palantir Foundry", "dataset"))
        else:
            raise ValueError(type_)
    except httpx.HTTPStatusError as e:
        raise ValueError(f"{e.response.status_code} from {e.request.url.host}: {e.response.text[:200]}") from e
    return frames, warns


GA4_REPORTS = {
    "Traffic by date": {"dimensions": ["date"], "metrics": ["activeUsers", "sessions", "screenPageViews", "conversions", "totalRevenue"]},
    "Acquisition by channel": {"dimensions": ["date", "sessionDefaultChannelGroup"], "metrics": ["sessions", "activeUsers", "conversions", "totalRevenue"]},
    "Pages and screens": {"dimensions": ["pagePath"], "metrics": ["screenPageViews", "activeUsers", "averageSessionDuration"]},
    "Users by country": {"dimensions": ["date", "country"], "metrics": ["activeUsers", "sessions"]},
    "Devices": {"dimensions": ["date", "deviceCategory"], "metrics": ["activeUsers", "sessions", "engagementRate"]},
    "Events": {"dimensions": ["date", "eventName"], "metrics": ["eventCount", "totalUsers"]},
}


def _looker(c):
    base = c["base_url"].rstrip("/")
    r = httpx.post(f"{base}/api/4.0/login", data={"client_id": c["client_id"], "client_secret": c["client_secret"]}, timeout=60)
    r.raise_for_status()
    return base, {"Authorization": f"token {r.json()['access_token']}"}


def _dbt(c, query):
    r = httpx.post(c.get("graphql_url") or "https://semantic-layer.cloud.getdbt.com/api/graphql", json={"query": query},
                   headers={"Authorization": f"Bearer {c['token']}"}, timeout=120)
    r.raise_for_status()
    j = r.json()
    if j.get("errors"):
        raise ValueError("; ".join(e.get("message", "") for e in j["errors"])[:300])
    return j["data"]


def _odata_auth(c):
    if c.get("bearer"):
        return {"Authorization": f"Bearer {c['bearer']}"}, None
    return {}, ((c["username"], c.get("password") or "") if c.get("username") else None)


def _dig(obj, path):
    for p in [x for x in (path or "").split(".") if x]:
        obj = obj.get(p) if isinstance(obj, dict) else (obj[int(p)] if isinstance(obj, list) and p.isdigit() else None)
        if obj is None:
            return None
    return obj


def _rest(c, limit):
    headers = json.loads(c["headers"]) if c.get("headers") else {}
    body = json.loads(c["body"]) if c.get("body") else None
    url, rows, pages = c["url"], [], 0
    while url and len(rows) < limit and pages < 200:
        r = httpx.request(c.get("method") or "GET", url, headers=headers, json=body, timeout=120, follow_redirects=True)
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        if "json" not in ctype and not r.text.lstrip().startswith(("{", "[")):
            return pd.read_csv(io.BytesIO(r.content), sep=None, engine="python", nrows=limit)
        j = r.json()
        recs = _dig(j, c.get("records_path")) if c.get("records_path") else j
        if isinstance(recs, dict):
            lists = [v for v in recs.values() if isinstance(v, list)]
            recs = max(lists, key=len) if lists else [recs]
        rows += recs or []
        url = _dig(j, c.get("next_path")) if c.get("next_path") else None
        pages += 1
    return pd.json_normalize(rows[:limit], max_level=1)


# ============================================================================ dispatch
FAMILY = {
    "dbapi": (dbapi_objects, dbapi_load), "hs2": (dbapi_objects, dbapi_load), "trino": (trino_objects, trino_load),
    "flight": (flight_objects, flight_load), "storage": (storage_objects, storage_load), "api": (api_objects, api_load),
}


def finalize_types():
    """Alias entries ("deprecated" duplicates) inherit fields from their implementation."""
    for k, v in EXTRA_TYPES.items():
        if v.get("fields") is None:
            base = EXTRA_TYPES[v["impl"]]
            v["fields"] = base["fields"]
            v.setdefault("hint", base.get("hint"))


finalize_types()
