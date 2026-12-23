"""Source registry for the Data Connection Wizard.

Every source type declares the form fields it needs and implements:
  list_objects(config, files) -> [{"name", "kind", "detail"}]   (step 1 "Test & continue" -> step 2)
  load(config, objects, files) -> (frames, warnings)            frames = [(name, DataFrame, group, kind)]
Files arrive as [(filename, bytes)] and are persisted in the store, so file connections survive restarts.
"""
from __future__ import annotations

import io
import json
import os
import re
from urllib.parse import quote

import httpx
import pandas as pd
from sqlalchemy import MetaData, Table, create_engine, inspect, select, text
from sqlalchemy.engine import URL

ROW_LIMIT = int(os.environ.get("IE_ROW_LIMIT", 200_000))

# ====================================================================== field specs (drive the UI form)
F_HOST = {"key": "host", "label": "Host", "placeholder": "db.example.com", "required": True}
F_DB = {"key": "database", "label": "Database", "placeholder": "production_db", "required": True}
F_USER = {"key": "username", "label": "Username", "placeholder": "app_user", "required": True}
F_PASS = {"key": "password", "label": "Password", "type": "password", "secret": True}
F_SCHEMA = {"key": "schema", "label": "Schema (optional)", "placeholder": "all schemas", "advanced": True}


def _port(p):
    return {"key": "port", "label": "Port", "default": str(p), "half": True}


SF_FIELDS = [
    {"key": "auth_mode", "label": "Method", "default": "Sign in with Salesforce",
     "options": ["Sign in with Salesforce", "OAuth client credentials", "JWT bearer (certificate)", "Session ID / access token",
                 "Username + password + token", "Use server .env settings"]},
    {"key": "oauth_ref", "label": "Salesforce sign-in", "secret": True, "required": True, "when": {"auth_mode": ["Sign in with Salesforce"]}},
    {"key": "domain", "label": "Login domain", "default": "login", "placeholder": "login · test · acme.my · https://acme.my.salesforce.com",
     "when": {"auth_mode": ["Username + password + token", "OAuth client credentials", "JWT bearer (certificate)"]}},
    {"key": "username", "label": "Username", "placeholder": "you@company.com", "half": True,
     "when": {"auth_mode": ["Username + password + token", "JWT bearer (certificate)"]}},
    {"key": "password", "label": "Password", "type": "password", "secret": True, "half": True, "when": {"auth_mode": ["Username + password + token"]}},
    {"key": "security_token", "label": "Security token", "type": "password", "secret": True, "placeholder": "blank if your IP is trusted",
     "when": {"auth_mode": ["Username + password + token"]}},
    {"key": "consumer_key", "label": "Consumer key (Connected App)", "half": True,
     "when": {"auth_mode": ["OAuth client credentials", "JWT bearer (certificate)"]}},
    {"key": "consumer_secret", "label": "Consumer secret", "type": "password", "secret": True, "half": True, "when": {"auth_mode": ["OAuth client credentials"]}},
    {"key": "private_key", "label": "Private key (PEM)", "type": "textarea", "secret": True, "placeholder": "-----BEGIN PRIVATE KEY-----",
     "when": {"auth_mode": ["JWT bearer (certificate)"]}},
    {"key": "instance_url", "label": "Instance URL", "placeholder": "https://acme.my.salesforce.com", "when": {"auth_mode": ["Session ID / access token"]}},
    {"key": "access_token", "label": "Session ID / access token", "type": "password", "secret": True, "when": {"auth_mode": ["Session ID / access token"]}},
    {"key": "column_names", "label": "Column names", "default": "Field labels", "options": ["Field labels", "API names"], "advanced": True},
    {"key": "api_version", "label": "API version (blank = newest)", "placeholder": "62.0", "advanced": True},
]

_TB_OAUTH = {"auth_mode": ["Sign in with Tableau Cloud"]}
_TB_PAT = {"auth_mode": ["Personal access token"]}

SOURCE_TYPES: dict[str, dict] = {
    # ---------------------------------------------------------------- databases
    "mysql": {"label": "MySQL", "group": "databases", "icon": "mysql",
              "fields": [{**F_HOST, "half": True}, _port(3306), F_DB, {**F_USER, "half": True}, {**F_PASS, "half": True}]},
    "postgresql": {"label": "PostgreSQL", "group": "databases", "icon": "postgresql",
                   "fields": [{**F_HOST, "half": True}, _port(5432), F_DB, {**F_USER, "half": True}, {**F_PASS, "half": True},
                              F_SCHEMA, {"key": "sslmode", "label": "SSL mode", "default": "prefer", "advanced": True,
                                         "options": ["disable", "prefer", "require", "verify-full"]}]},
    "mssql": {"label": "Microsoft SQL Server", "group": "databases", "icon": "mssql",
              "fields": [{**F_HOST, "half": True}, _port(1433), F_DB, {**F_USER, "half": True}, {**F_PASS, "half": True}, F_SCHEMA]},
    "oracle": {"label": "Oracle", "group": "databases", "icon": "oracle",
               "fields": [{**F_HOST, "half": True}, _port(1521),
                          {"key": "database", "label": "Service name", "placeholder": "ORCLPDB1", "required": True},
                          {**F_USER, "half": True}, {**F_PASS, "half": True}, F_SCHEMA]},
    "sap_hana": {"label": "SAP HANA", "group": "databases", "icon": "sap_hana",
                 "fields": [{**F_HOST, "placeholder": "xxxx.hana.trial-us10.hanacloud.ondemand.com", "half": True}, _port(443),
                            {**F_USER, "half": True}, {**F_PASS, "half": True}, F_SCHEMA,
                            {"key": "encrypt", "label": "Encrypt connection (TLS)", "type": "checkbox", "default": True, "advanced": True}],
                 "hint": "SAP HANA Cloud, SAP Datasphere (database user) or on-premise HANA. HANA Cloud uses port 443; "
                         "on-premise is usually 3<instance>15 (e.g. 30015). Leave Schema empty to use the user's own schema."},
    "rds_mysql": {"label": "AWS RDS MySQL", "group": "databases", "icon": "aws",
                  "fields": [{**F_HOST, "placeholder": "mydb.abc123.ap-south-1.rds.amazonaws.com", "half": True}, _port(3306), F_DB,
                             {**F_USER, "half": True}, {**F_PASS, "half": True},
                             {"key": "ssl", "label": "Use SSL", "type": "checkbox", "default": True, "advanced": True}]},
    "sqlite": {"label": "SQLite file", "group": "databases", "icon": "sqlite", "upload": [".db", ".sqlite", ".sqlite3"],
               "fields": []},
    "sql_url": {"label": "Other (connection URL)", "group": "databases", "icon": "db",
                "fields": [{"key": "url", "label": "SQLAlchemy URL", "secret": True, "required": True,
                            "placeholder": "snowflake://user:pass@account/db/schema?warehouse=WH"}, F_SCHEMA]},
    # ---------------------------------------------------------------- files
    "excel": {"label": "Excel workbook", "group": "files", "icon": "excel", "upload": [".xlsx", ".xlsm", ".xls"], "fields": []},
    "csv": {"label": "Text / CSV", "group": "files", "icon": "csv", "upload": [".csv", ".tsv", ".txt", ".json"], "fields": []},
    "xml": {"label": "XML", "group": "files", "icon": "xml", "upload": [".xml"], "fields": []},
    "folder": {"label": "Folder", "group": "files", "icon": "folder", "upload": "folder", "fields": []},
    "pdf": {"label": "PDF", "group": "files", "icon": "pdf", "upload": [".pdf"], "fields": []},
    "parquet": {"label": "Parquet", "group": "files", "icon": "parquet", "upload": [".parquet"], "fields": []},
    "sharepoint": {"label": "SharePoint folder", "group": "files", "icon": "sharepoint",
                   "fields": [{"key": "site_url", "label": "Site URL", "placeholder": "https://contoso.sharepoint.com/sites/Finance", "required": True},
                              {"key": "folder_path", "label": "Folder path", "placeholder": "Shared Documents/Reports", "required": True},
                              {"key": "tenant_id", "label": "Tenant ID", "required": True, "half": True},
                              {"key": "client_id", "label": "Client (app) ID", "required": True, "half": True},
                              {"key": "client_secret", "label": "Client secret", "type": "password", "secret": True, "required": True}],
                   "hint": "Uses a Microsoft Entra app registration with the Graph Sites.Read.All application permission."},
    "web": {"label": "Web / API URL", "group": "files", "icon": "web",
            "fields": [{"key": "url", "label": "URL", "placeholder": "https://…/export?format=csv", "required": True},
                       {"key": "auth", "label": "Authorization header (optional)", "type": "password", "secret": True}]},
    # ---------------------------------------------------------------- MCP / apps
    "tableau": {"label": "Tableau", "group": "mcp", "icon": "tableau", "oauth": "tableau",
                "fields": [{"key": "auth_mode", "label": "Method", "default": "Sign in with Tableau Cloud",
                            "options": ["Sign in with Tableau Cloud", "Personal access token"]},
                           {"key": "oauth_ref", "label": "Tableau sign-in", "secret": True, "required": True, "when": _TB_OAUTH},
                           {"key": "server_url", "label": "Tableau address (copy it from your browser while Tableau is open)",
                            "placeholder": "https://prod-apsoutheast-b.online.tableau.com/#/site/mycompany/home", "required": True, "when": _TB_PAT},
                           {"key": "token_name", "label": "Token name", "required": True, "half": True, "when": _TB_PAT},
                           {"key": "token_secret", "label": "Token secret", "type": "password", "secret": True, "required": True, "half": True, "when": _TB_PAT},
                           {"key": "site", "label": "Site (only if the address has no /site/ part)", "placeholder": "mycompany", "advanced": True, "when": _TB_PAT},
                           {"key": "project", "label": "Only this project (optional)", "advanced": True, "when": _TB_PAT}],
                "hint": "Needed for Tableau Server, or if you prefer a token. In Tableau: your avatar, My Account Settings, "
                        "Personal Access Tokens, Create. Make one just for Data Insights, because using the same token in two places signs one of them out."},
    "powerbi": {"label": "Power BI", "group": "apps", "icon": "powerbi",
                "fields": [{"key": "auth_mode", "label": "Sign-in method", "default": "Service principal",
                            "options": ["Service principal", "Access token"]},
                           {"key": "tenant_id", "label": "Tenant ID", "required": True, "half": True, "when": {"auth_mode": ["Service principal"]}},
                           {"key": "client_id", "label": "Client (app) ID", "required": True, "half": True, "when": {"auth_mode": ["Service principal"]}},
                           {"key": "client_secret", "label": "Client secret", "type": "password", "secret": True, "required": True,
                            "when": {"auth_mode": ["Service principal"]}},
                           {"key": "access_token", "label": "Access token", "type": "password", "secret": True, "required": True,
                            "when": {"auth_mode": ["Access token"]}},
                           {"key": "workspace", "label": "Workspace (optional)", "placeholder": "all workspaces the app can see", "half": True},
                           {"key": "tables", "label": "Tables (optional)", "placeholder": "Sales, Customers", "half": True, "advanced": True}],
                "hint": "Reads semantic models (datasets) with DAX through the Power BI REST API. Use a Microsoft Entra app, "
                        "allow service principals in the Power BI admin portal, and add the app to the workspace as a Member "
                        "or Viewer with Build permission. Each table becomes an object you can pick."},
    "salesforce": {"label": "Salesforce", "group": "mcp", "icon": "salesforce", "oauth": "salesforce", "fields": SF_FIELDS,
                   "hint": "Works with any org: every queryable standard and custom object is discovered automatically, "
                           "lookups become readable names, and columns use your org's field labels."},
}


from . import store as _store  # noqa: E402
from .extra_sources import EXTRA_TYPES, FAMILY, finalize_types  # noqa: E402
finalize_types()

_BADGES = {"mysql": ("My", "#00758f"), "postgresql": ("Pg", "#336791"), "mssql": ("MS", "#cc2927"), "oracle": ("Or", "#c74634"),
           "rds_mysql": ("RDS", "#ff9900"), "sqlite": ("SQ", "#0f80cc"), "sql_url": ("DB", "#6b7280"), "excel": ("XLS", "#1d6f42"),
           "csv": ("CSV", "#475569"), "xml": ("XML", "#2563eb"), "folder": ("▤", "#d4a017"), "pdf": ("PDF", "#d93025"),
           "parquet": ("PQ", "#3b82f6"), "sharepoint": ("SP", "#038387"), "web": ("URL", "#6b7280"), "tableau": ("Tb", "#e97627"),
           "salesforce": ("SF", "#00a1e0"), "sap_hana": ("SAP", "#0070f2"), "powerbi": ("BI", "#f2c811")}
for _k, (_b, _c) in _BADGES.items():
    SOURCE_TYPES[_k].update(badge=_b, color=_c)
SOURCE_TYPES.update(EXTRA_TYPES)
_store.SECRET_FIELDS.update(f["key"] for t in SOURCE_TYPES.values() for f in t["fields"] if f.get("secret"))


_LOGO_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "logos")


def _logo(type_id: str) -> str | None:
    for ext in ("svg", "png"):
        if os.path.exists(os.path.join(_LOGO_DIR, f"{type_id}.{ext}")):
            return f"/static/logos/{type_id}.{ext}"
    return None


# The connectors shown in the wizard (at most 10, in this order). Saved connections of any other type keep working.
# Override with IE_CONNECTORS=salesforce,tableau,... (any ids from SOURCE_TYPES).
VISIBLE_DEFAULT = ["salesforce", "sf_data_cloud", "tableau", "powerbi", "excel", "csv", "oracle", "sap_hana", "mssql", "snowflake"]
SHOWCASE_GROUP = {"salesforce": "apps", "sf_data_cloud": "apps", "tableau": "apps", "powerbi": "apps",
                  "excel": "files", "csv": "files", "oracle": "databases", "sap_hana": "databases", "mssql": "databases",
                  "snowflake": "databases"}


def visible_ids() -> list[str]:
    raw = [x.strip() for x in os.environ.get("IE_CONNECTORS", "").split(",") if x.strip()]
    ids = [x for x in (raw or VISIBLE_DEFAULT) if x in SOURCE_TYPES]
    return list(dict.fromkeys(ids))[:10]


def public_types(include_hidden: bool = False) -> list[dict]:
    vis = visible_ids()
    items = []
    for k, v in SOURCE_TYPES.items():
        if k not in vis and not include_hidden:
            continue
        t = {"id": k, "logo": _logo(k), **{kk: vv for kk, vv in v.items() if kk not in ("family", "engine", "impl", "flavor")}}
        if k in vis:
            t["group"] = SHOWCASE_GROUP.get(k, t["group"] if t["group"] in ("apps", "files", "databases") else "apps")
        t["hidden"] = k not in vis
        items.append(t)
    return sorted(items, key=lambda t: (t["hidden"], vis.index(t["id"]) if t["id"] in vis else 99, t["label"].lower()))


# ====================================================================== databases
ENGINE_ALIAS = {"mysql": "mysql", "mysql_ssl": "rds_mysql", "postgresql": "postgresql", "mssql": "mssql"}


def db_url(type_: str, c: dict) -> tuple[str | URL, dict]:
    from .extra_sources import EXTRA_TYPES
    if type_ in EXTRA_TYPES and EXTRA_TYPES[type_]["family"] == "sqlalchemy":
        eng = EXTRA_TYPES[type_]["engine"]
        if eng == "cloud_sql":
            eng = {"MySQL": "mysql", "SQL Server": "mssql"}.get(c.get("engine"), "postgresql")
        base = ENGINE_ALIAS[eng]
        if base == "rds_mysql" and c.get("ssl") in (False, "false", "off", 0):
            base = "mysql"
        return db_url(base, c)
    args: dict = {}
    port = int(c.get("port") or {"mysql": 3306, "rds_mysql": 3306, "postgresql": 5432, "mssql": 1433, "oracle": 1521}.get(type_, 0)) or None
    common = dict(username=c.get("username") or None, password=c.get("password") or None, host=c.get("host"), port=port)
    if type_ in ("mysql", "rds_mysql"):
        url = URL.create("mysql+pymysql", database=c.get("database"), **common)
        if type_ == "rds_mysql" and c.get("ssl", True) not in (False, "false", "off", 0):
            args["connect_args"] = {"ssl": {"check_hostname": False}}
    elif type_ == "postgresql":
        url = URL.create("postgresql+psycopg2", database=c.get("database"), **common,
                         query={"sslmode": c.get("sslmode") or "prefer"})
    elif type_ == "mssql":
        url = URL.create("mssql+pymssql", database=c.get("database"), **common)
    elif type_ == "oracle":
        url = URL.create("oracle+oracledb", **common, query={"service_name": c.get("database") or ""})
    elif type_ == "sap_hana":
        enc = c.get("encrypt", True) not in (False, "false", "off", 0)
        url = URL.create("hana+hdbcli", username=common["username"], password=common["password"], host=c.get("host"),
                         port=int(c.get("port") or 443),
                         query={"encrypt": "true", "sslValidateCertificate": "true"} if enc else {})
    elif type_ == "sql_url":
        url = c["url"]
    else:
        raise ValueError(f"Unknown database type {type_}")
    return url, args


def _engine(type_, c, files):
    if type_ == "sqlite":
        if not files:
            raise ValueError("Upload a SQLite database file.")
        path = _sqlite_path(files[0])
        return create_engine(f"sqlite:///{path}")
    url, args = db_url(type_, c)
    return create_engine(url, pool_pre_ping=True, **args)


def _sqlite_path(f) -> str:
    import hashlib
    import tempfile
    name, data = f
    p = os.path.join(tempfile.gettempdir(), f"ie_{hashlib.md5(data).hexdigest()}.sqlite")
    if not os.path.exists(p):
        with open(p, "wb") as fh:
            fh.write(data)
    return p


SYSTEM_SCHEMAS = {"information_schema", "pg_catalog", "pg_toast", "sys", "mysql", "performance_schema", "guest",
                  "db_owner", "db_accessadmin", "db_securityadmin", "db_ddladmin", "db_backupoperator",
                  "db_datareader", "db_datawriter", "db_denydatareader", "db_denydatawriter", "ctxsys", "mdsys",
                  "outln", "system", "xdb", "wmsys", "ordsys", "dbsnmp", "appqossys", "audsys", "gsmadmin_internal"}


def _db_objects(type_, c, files):
    eng = _engine(type_, c, files)
    try:
        with eng.connect() as cx:
            cx.execute(text({"oracle": "SELECT 1 FROM dual", "hana": "SELECT 1 FROM DUMMY"}.get(eng.dialect.name, "SELECT 1")))
        try:
            insp = inspect(eng)
            default = insp.default_schema_name
        except Exception:  # noqa: BLE001 — PostgreSQL-protocol servers (Incorta, Denodo…) without a full pg_catalog
            return _info_schema_objects(eng, c), {"dialect": eng.dialect.name}
        schemas = [c["schema"]] if c.get("schema") else [s for s in insp.get_schema_names()
                                                         if s.lower() not in SYSTEM_SCHEMAS and not s.lower().startswith(("pg_", "apex_"))]
        if eng.dialect.name in ("oracle", "hana") and not c.get("schema"):
            schemas = [default]
        out = []
        for s in schemas[:20]:
            sch = None if s == default else s
            for kind, names in (("table", insp.get_table_names(schema=sch)), ("view", insp.get_view_names(schema=sch))):
                for n in names:
                    try:
                        ncols = len(insp.get_columns(n, schema=sch))
                    except Exception:  # noqa: BLE001
                        ncols = None
                    out.append({"name": f"{s}.{n}" if sch else n, "kind": kind,
                                "detail": f"{ncols} columns" if ncols is not None else ""})
        return out, {"dialect": eng.dialect.name, "server_version": ".".join(map(str, eng.dialect.server_version_info or ()))}
    finally:
        eng.dispose()


def _info_schema_objects(eng, c):
    sql = "SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_schema NOT IN ('information_schema','pg_catalog')"
    if c.get("schema"):
        sql += f" AND table_schema = '{c['schema']}'"
    with eng.connect() as cx:
        rows = cx.execute(text(sql)).fetchall()
    return [{"name": f"{r[0]}.{r[1]}" if r[0] not in ("public", None, "") else r[1], "kind": "view" if "VIEW" in str(r[2]).upper() else "table",
             "detail": r[0] or ""} for r in rows]


def _db_load(type_, c, objects, files, limit=None):
    limit = limit or ROW_LIMIT
    eng = _engine(type_, c, files)
    frames, warns = [], []
    label = c.get("database") or (files[0][0] if files else "database")
    try:
        md = MetaData()
        with eng.connect() as cx:
            for o in objects:
                name = o if isinstance(o, str) else o["name"]
                sch, tbl = (name.split(".", 1) if "." in name and not _exists(eng, name) else (None, name))
                try:
                    try:
                        t = Table(tbl, md, autoload_with=eng, schema=sch)
                        df = pd.read_sql(select(t).limit(limit), cx)
                    except Exception:  # noqa: BLE001 — reflection unsupported: plain quoted SELECT
                        cx.rollback()
                        q = eng.dialect.identifier_preparer.quote
                        ident = ".".join(q(p) for p in ([sch, tbl] if sch else [tbl]))
                        df = pd.read_sql(text(f"SELECT * FROM {ident} LIMIT {int(limit)}"), cx)
                    if len(df) == limit and limit == ROW_LIMIT:
                        warns.append(f"'{name}' capped at {ROW_LIMIT:,} rows.")
                    frames.append((name, df, label, "table"))
                except Exception as e:  # noqa: BLE001
                    warns.append(f"Could not read '{name}': {e}")
    finally:
        eng.dispose()
    return frames, warns


def _exists(eng, name):
    try:
        return inspect(eng).has_table(name)
    except Exception:  # noqa: BLE001
        return False


def discover_databases(type_: str, c: dict) -> list[str]:
    from .connectors.sql import discover_databases as disc
    url, _ = db_url(type_, {**c, "database": c.get("database") or {"postgresql": "postgres", "mssql": "master"}.get(type_, "")})
    return disc(url if isinstance(url, str) else url.render_as_string(hide_password=False))


# ====================================================================== files
def parse_file(filename: str, data: bytes) -> list[tuple[str, pd.DataFrame, str]]:
    base, ext = os.path.splitext(os.path.basename(filename))
    ext = ext.lower()
    out = []
    if ext in (".csv", ".txt"):
        out.append((base, pd.read_csv(io.BytesIO(data), sep=None, engine="python"), "file"))
    elif ext == ".tsv":
        out.append((base, pd.read_csv(io.BytesIO(data), sep="\t"), "file"))
    elif ext in (".xlsx", ".xlsm", ".xls"):
        sheets = pd.read_excel(io.BytesIO(data), sheet_name=None)
        for sh, df in sheets.items():
            out.append((base if len(sheets) == 1 else f"{base} - {sh}", df, "sheet"))
    elif ext == ".json":
        from .connectors.files import _json_to_df
        out.append((base, _json_to_df(data), "file"))
    elif ext == ".parquet":
        out.append((base, pd.read_parquet(io.BytesIO(data)), "file"))
    elif ext == ".xml":
        out.append((base, _read_xml(data), "file"))
    elif ext == ".pdf":
        out += _read_pdf(base, data)
    else:
        raise ValueError(f"Unsupported file type '{ext}'")
    return [(n, df, k) for n, df, k in out if df is not None and not df.empty]


def _read_xml(data: bytes) -> pd.DataFrame:
    try:
        df = pd.read_xml(io.BytesIO(data))
        if len(df) > 1 and df.shape[1] > 1:
            return df
    except Exception:  # noqa: BLE001
        pass
    # fall back to the most repeated element that has child elements (e.g. <orders><order>…</order>…)
    from lxml import etree
    root = etree.fromstring(data)
    counts: dict = {}
    for el in root.iter():
        if len(el):
            counts[el.tag] = counts.get(el.tag, 0) + 1
    tag = max(counts, key=counts.get)
    rows = [{**el.attrib, **{c.tag: c.text for c in el if not len(c)}} for el in root.iter(tag)]
    return pd.DataFrame(rows)


def _read_pdf(base: str, data: bytes):
    import pdfplumber
    out = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for pno, page in enumerate(pdf.pages[:200], start=1):
            for tno, tbl in enumerate(page.extract_tables() or [], start=1):
                rows = [r for r in tbl if r and any(x not in (None, "") for x in r)]
                if len(rows) < 2:
                    continue
                header = [str(h or f"col_{i}").strip().replace("\n", " ") for i, h in enumerate(rows[0])]
                df = pd.DataFrame(rows[1:], columns=header)
                out.append((f"{base} p{pno} t{tno}", df, "pdf_table"))
    return out


def _file_frames(files):
    frames, warns = [], []
    for fn, data in files:
        try:
            for name, df, kind in parse_file(fn, data):
                frames.append((name, df, os.path.splitext(os.path.basename(fn))[0], kind))
        except Exception as e:  # noqa: BLE001
            warns.append(f"Skipped '{fn}': {e}")
    return frames, warns


# ---------------------------------------------------------------- SharePoint (Microsoft Graph)
def _sp_files(c) -> list[tuple[str, bytes]]:
    tok = httpx.post(f"https://login.microsoftonline.com/{c['tenant_id']}/oauth2/v2.0/token", data={
        "grant_type": "client_credentials", "client_id": c["client_id"], "client_secret": c["client_secret"],
        "scope": "https://graph.microsoft.com/.default"}, timeout=30)
    tok.raise_for_status()
    h = {"Authorization": f"Bearer {tok.json()['access_token']}"}
    m = re.match(r"https://([^/]+)(/sites/[^/]+|/teams/[^/]+)?", c["site_url"].rstrip("/"))
    if not m:
        raise ValueError("Site URL should look like https://contoso.sharepoint.com/sites/Finance")
    host, path = m.group(1), m.group(2) or ""
    site = httpx.get(f"https://graph.microsoft.com/v1.0/sites/{host}:{path}", headers=h, timeout=30)
    site.raise_for_status()
    folder = re.sub(r"^/?(Shared Documents|Documents)/?", "", c["folder_path"].strip("/"))
    url = f"https://graph.microsoft.com/v1.0/sites/{site.json()['id']}/drive/root" + (f":/{quote(folder)}:" if folder else "") + "/children"
    items = httpx.get(url, headers=h, timeout=30)
    items.raise_for_status()
    out = []
    for it in items.json().get("value", []):
        name = it.get("name", "")
        if "file" in it and os.path.splitext(name)[1].lower() in (".csv", ".tsv", ".txt", ".xlsx", ".xls", ".xlsm", ".json", ".parquet", ".xml", ".pdf"):
            r = httpx.get(it["@microsoft.graph.downloadUrl"], timeout=120, follow_redirects=True)
            r.raise_for_status()
            out.append((name, r.content))
    if not out:
        raise ValueError("No supported files (CSV, Excel, JSON, Parquet, XML, PDF) found in that folder.")
    return out


def _web_frames(c):
    from .connectors.url import load_url
    headers = {"Authorization": c["auth"]} if c.get("auth") else None
    frames, warns, _ = load_url(c["url"], headers=headers)
    return frames, warns


# ====================================================================== Tableau
def _tableau_target(c):
    """Accepts the server URL or any URL copied from the browser (…/#/site/<content-url>/…) and returns (server, site)."""
    from urllib.parse import urlparse
    raw = (c.get("server_url") or "").strip()
    if "://" not in raw:
        raw = "https://" + raw
    u = urlparse(raw)
    server = f"{u.scheme}://{u.netloc}"
    m = re.search(r"/site/([^/?#]+)", raw)
    site = (c.get("site") or "").strip() or (m.group(1) if m else "")
    if m and c.get("site") and c["site"].strip() != m.group(1):
        site = m.group(1)      # the URL is authoritative
    if re.search(r"\s", site):
        raise ValueError(f"Site '{site}' looks like the site's display name. Use its content URL (no spaces): the part after "
                         f"'/site/' in your browser's address bar, e.g. {server}/#/site/<content-url>/home — or paste that whole URL into Server URL.")
    return server, site


def _tableau_sign_in(c):
    import tableauserverclient as TSC
    from tableauserverclient.server.endpoint.exceptions import FailedSignInError
    server_url, site = _tableau_target(c)
    server = TSC.Server(server_url, use_server_version=True)
    auth = TSC.PersonalAccessTokenAuth((c.get("token_name") or "").strip(), (c.get("token_secret") or "").strip(), site_id=site)
    try:
        server.auth.sign_in(auth)
    except FailedSignInError as e:
        raise ValueError(f"Tableau rejected the sign-in ({e.code}: {e.detail or e.summary}). Check: "
                         f"1) Site = content URL '{site or '(default site)'}' (from the browser address bar after /site/, not the display name); "
                         "2) PAT name exactly as shown in My Account Settings (case-sensitive); "
                         "3) the PAT secret is current — a PAT is revoked after 15 days unused, expires, and is invalidated when the same PAT "
                         "signs in somewhere else at the same time (create a dedicated PAT for Data Insights); "
                         "4) Server URL is your pod, e.g. https://prod-apsoutheast-b.online.tableau.com.") from None
    return server


def _tableau_browser(c) -> bool:
    return str(c.get("auth_mode") or "").startswith("Sign in")


def _tableau_objects(c):
    import tableauserverclient as TSC

    from .tableau_cloud import recommend, unique_names
    missing = [lbl for k, lbl in (("server_url", "Tableau address"), ("token_name", "Token name"), ("token_secret", "Token secret")) if not c.get(k)]
    if missing:
        raise ValueError("Please fill in: " + ", ".join(missing))
    server = _tableau_sign_in(c)
    out, want = [], (c.get("project") or "").strip().lower()
    with _signed(server):
        books = {wb.id: wb for wb in TSC.Pager(server.workbooks)}
        for v in TSC.Pager(server.views):                 # one paged list instead of one call per workbook
            wb = books.get(v.workbook_id)
            project = (wb.project_name if wb else "") or ""
            if want and project.lower() != want:
                continue
            out.append({"name": f"{wb.name} / {v.name}" if wb else v.name, "kind": getattr(v, "sheet_type", None) or "view",
                        "detail": project, "ref": {"view_id": v.id}})
            if len(out) >= 2000:
                break
        sources_ = [{"name": f"{ds.name} (data source)", "kind": "datasource", "detail": ds.project_name or "", "ref": {"datasource_id": ds.id}}
                    for ds in TSC.Pager(server.datasources) if not want or (ds.project_name or "").lower() == want]
    return recommend(unique_names(sources_ + out))


class _signed:
    def __init__(self, server):
        self.server = server

    def __enter__(self):
        return self.server

    def __exit__(self, *a):
        try:
            self.server.auth.sign_out()
        except Exception:  # noqa: BLE001
            pass


class _Vds:
    """VizQL Data Service with an access token, answering like the hosted service so both share one loader."""

    def __init__(self, url, headers):
        self.url, self.headers = url, headers

    def _post(self, path, body):
        r = httpx.post(f"{self.url}/{path}", headers=self.headers, json=body, timeout=self.seconds)
        if r.status_code >= 400:
            try:
                j = r.json()
                why = f"{j.get('errorCode', '')} {j.get('message', '')}".strip()
            except ValueError:
                why = ""
            raise ValueError(why or f"Tableau answered with HTTP {r.status_code}")
        return r.json()

    def tool(self, name, datasourceLuid, query=None, limit=None, seconds=120):
        from .tableau_cloud import TooSlow
        self.seconds = max(5.0, seconds)
        try:
            return self._answer(name, datasourceLuid, query, limit)
        except httpx.TimeoutException:
            raise TooSlow(f"Tableau did not answer within {int(self.seconds)} seconds") from None

    def _answer(self, name, datasourceLuid, query, limit):
        ds = {"datasource": {"datasourceLuid": datasourceLuid}}
        if name == "get-datasource-metadata":
            return {"fieldGroups": [{"fields": [{**f, "name": f.get("fieldCaption") or f.get("fieldName")} for f in self._post("read-metadata", ds).get("data", [])]}]}
        opts = {"returnFormat": "OBJECTS", "disaggregate": False}
        try:
            return self._post("query-datasource", {**ds, "query": query, "options": {**opts, "rowLimit": limit}})
        except ValueError as e:
            if "rowlimit" not in str(e).lower():           # older Tableau versions don't know rowLimit
                raise
            j = self._post("query-datasource", {**ds, "query": query, "options": opts})
            return {"data": (j.get("data") or [])[:limit]}


def _tableau_load(c, objects, limit=None):
    from .tableau_cloud import _datasource
    server = _tableau_sign_in(c)
    frames, warns = [], []
    with _signed(server):
        vds = server.server_address.rstrip("/") + "/api/v1/vizql-data-service"
        hdr = {"X-Tableau-Auth": server.auth_token, "Content-Type": "application/json"}
        for o in objects:
            ref = (o.get("ref") or {}) if isinstance(o, dict) else {}
            name = o["name"] if isinstance(o, dict) else o
            try:
                if ref.get("view_id"):
                    v = server.views.get_by_id(ref["view_id"])
                    server.views.populate_csv(v)
                    df = pd.read_csv(io.BytesIO(b"".join(v.csv))).head(ROW_LIMIT)
                    frames.append((name, df, name.split(" / ")[0], "view"))
                elif ref.get("datasource_id"):
                    df, note = _datasource(_Vds(vds, hdr), ref["datasource_id"], min(limit or ROW_LIMIT, ROW_LIMIT))
                    if note:
                        warns.append(f"'{name}' {note}")
                    frames.append((name, df, "Published data sources", "datasource"))
            except Exception as e:  # noqa: BLE001
                warns.append(f"'{name}' skipped: {e}")
    return frames, warns


# ====================================================================== Salesforce
COMMON_SF = ["Account", "Opportunity", "Lead", "Contact", "Case", "Campaign", "OpportunityLineItem", "Product2",
             "Order", "OrderItem", "Contract", "Quote", "Task", "Event", "User", "Asset"]
SF_SKIP = re.compile(r"(History|Share|Feed|ChangeEvent|Tag|__mdt|__e|__x|Event$|Stream|Snapshot)$")


def _sf_objects(c):
    from . import salesforce
    return salesforce.list_objects(c)[0]


def _sf_load(c, objects, limit=None):
    from . import salesforce
    return salesforce.load(c, objects, limit)


# ====================================================================== dispatch
DB_TYPES = {"mysql", "postgresql", "mssql", "oracle", "rds_mysql", "sqlite", "sql_url", "sap_hana"} | \
    {k for k, v in EXTRA_TYPES.items() if v["family"] == "sqlalchemy"}
FILE_TYPES = {"excel", "csv", "xml", "folder", "pdf", "parquet"}


def list_objects(type_: str, c: dict, files: list) -> tuple[list[dict], dict]:
    if type_ not in SOURCE_TYPES:
        raise ValueError(f"Unknown source type '{type_}'")
    def shown(f):
        w = f.get("when") or {}
        return all((c.get(k) or next((x.get("default") for x in SOURCE_TYPES[type_]["fields"] if x["key"] == k), None)) in v for k, v in w.items())
    if SOURCE_TYPES[type_].get("oauth") and not c.get("auth_mode") and not c.get("oauth_ref"):
        c, given = {**c, "auth_mode": "Personal access token" if type_ == "tableau" else "-"}, c     # saved before browser sign-in existed
    else:
        given = c
    if c.get("auth_mode") in ("Sign in with Tableau Cloud", "Sign in with Salesforce") and not c.get("oauth_ref"):
        raise ValueError(f"Please choose {c['auth_mode']} first.")
    missing = [f["label"] for f in SOURCE_TYPES[type_]["fields"] if f.get("required") and shown(f) and not str(c.get(f["key"]) or "").strip()]
    if missing:
        raise ValueError("Please fill in: " + ", ".join(missing))
    c = given
    if type_ in DB_TYPES:
        return _db_objects(type_, c, files)
    if type_ in EXTRA_TYPES:
        return FAMILY[EXTRA_TYPES[type_]["family"]][0](type_, c, files)
    if type_ in FILE_TYPES or type_ in ("sharepoint", "web"):
        if type_ == "sharepoint":
            files = _sp_files(c)
        if type_ == "web":
            frames, _ = _web_frames(c)
        else:
            if not files:
                raise ValueError("Upload at least one file.")
            frames, warns = _file_frames(files)
            if not frames:
                raise ValueError("No tables could be read from the uploaded file(s). " + " ".join(warns))
        return [{"name": n, "kind": k, "detail": f"{len(df):,} rows · {df.shape[1]} columns"} for n, df, _, k in frames], {}
    if type_ == "tableau":
        if _tableau_browser(c):
            from . import tableau_cloud
            return tableau_cloud.list_objects(c)
        return _tableau_objects(c), {"site": _tableau_target(c)[1]}
    if type_ == "powerbi":
        from . import powerbi
        return powerbi.list_objects(c)
    if type_ == "salesforce":
        from . import salesforce
        return salesforce.list_objects(c)
    raise ValueError(type_)


def load(type_: str, c: dict, objects: list, files: list, limit: int | None = None) -> tuple[list, list]:
    names = {o if isinstance(o, str) else o["name"] for o in objects}
    if type_ in DB_TYPES:
        return _db_load(type_, c, objects, files, limit)
    if type_ in EXTRA_TYPES:
        return FAMILY[EXTRA_TYPES[type_]["family"]][1](type_, c, objects, files, limit)
    if type_ in FILE_TYPES or type_ in ("sharepoint", "web"):
        if type_ == "sharepoint":
            files = _sp_files(c)
        frames, warns = _web_frames(c) if type_ == "web" else _file_frames(files)
        return [f for f in frames if f[0] in names], warns
    if type_ == "tableau":
        if _tableau_browser(c):
            from . import tableau_cloud
            return tableau_cloud.load(c, objects, limit)
        return _tableau_load(c, objects, limit)
    if type_ == "powerbi":
        from . import powerbi
        return powerbi.load(c, objects, limit)
    if type_ == "salesforce":
        return _sf_load(c, objects, limit)
    raise ValueError(type_)


# ====================================================================== rules ("teach the context")
_SAFE_EXPR = re.compile(r"^[\w\s`.+\-*/()%<>=!&|,]+$")


def apply_rules(frames: list, rules: dict) -> tuple[list, list]:
    """Row filters and calculated fields are applied to the data; synonyms & directions are attached later."""
    rules = rules or {}
    out, warns = [], []
    for name, df, group, kind in frames:
        for f in rules.get("filters") or []:
            if f.get("table") and f["table"] != name:
                continue
            col, op, val = f.get("column"), f.get("op", "="), f.get("value")
            if col not in df.columns:
                continue
            s = df[col]
            v = pd.to_numeric(pd.Series([val]), errors="coerce").iloc[0] if pd.api.types.is_numeric_dtype(s) else val
            vals = [x.strip() for x in str(val).split(",")] if op in ("in", "not in") else None
            try:
                mask = {"=": s.astype(str) == str(val), "!=": s.astype(str) != str(val),
                        ">": s > v, ">=": s >= v, "<": s < v, "<=": s <= v,
                        "in": s.astype(str).isin(vals or []), "not in": ~s.astype(str).isin(vals or []),
                        "contains": s.astype(str).str.contains(str(val), case=False, na=False)}[op]
                before = len(df)
                df = df[mask]
                if before != len(df):
                    warns.append(f"Rule on '{name}': kept rows where {col} {op} {val} ({before - len(df):,} excluded).")
            except Exception as e:  # noqa: BLE001
                warns.append(f"Filter rule on {col} skipped: {e}")
        for cf in rules.get("calculated") or []:
            if cf.get("table") and cf["table"] != name:
                continue
            expr, cname = (cf.get("expression") or "").strip(), (cf.get("name") or "").strip()
            if not expr or not cname or not _SAFE_EXPR.match(expr):
                continue
            try:
                df = df.copy()
                df[cname] = df.eval(expr, engine="python")
            except Exception:  # noqa: BLE001
                pass  # the expression's columns aren't in this table
        out.append((name, df, group, kind))
    return out, warns
