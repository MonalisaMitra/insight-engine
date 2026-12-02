"""Any SQLAlchemy-supported database: PostgreSQL, MySQL, SQL Server, SQLite, Snowflake, BigQuery, Redshift, Oracle...

Examples of connection URLs
  sqlite:///data/demo_retail.db
  postgresql+psycopg2://user:pass@host:5432/dbname
  mysql+pymysql://user:pass@host:3306/dbname
  mssql+pyodbc://user:pass@host/db?driver=ODBC+Driver+18+for+SQL+Server
  snowflake://user:pass@account/db/schema?warehouse=WH      (pip install snowflake-sqlalchemy)
  bigquery://project/dataset                                 (pip install sqlalchemy-bigquery)
"""
from __future__ import annotations

import pandas as pd
from sqlalchemy import MetaData, Table, create_engine, inspect, select, text


def load_sql(url: str, schema: str | None = None, tables: list[str] | None = None,
             query: str | None = None, query_name: str = "custom_query",
             row_limit: int = 200_000, max_tables: int = 40):
    engine = create_engine(url)
    frames, warnings = [], []
    db_name = engine.url.database or engine.url.host or engine.url.drivername
    db_name = str(db_name).split("/")[-1]
    with engine.connect() as conn:
        if query:
            df = pd.read_sql(text(query), conn)
            frames.append((query_name, df.head(row_limit), db_name, "query"))
        else:
            insp = inspect(engine)
            names = insp.get_table_names(schema=schema) + insp.get_view_names(schema=schema)
            if tables:
                wanted = {t.lower() for t in tables}
                names = [n for n in names if n.lower() in wanted]
            if len(names) > max_tables:
                warnings.append(f"Database has {len(names)} tables; loaded the first {max_tables}. "
                                "List specific tables to choose others.")
                names = names[:max_tables]
            md = MetaData()
            for n in names:
                try:
                    t = Table(n, md, autoload_with=engine, schema=schema)
                    df = pd.read_sql(select(t).limit(row_limit), conn)
                    if len(df) == row_limit:
                        warnings.append(f"'{n}' was capped at {row_limit:,} rows.")
                    frames.append((n, df, db_name, "table"))
                except Exception as e:  # noqa: BLE001
                    warnings.append(f"Could not read '{n}': {e}")
    engine.dispose()
    return frames, warnings, {"dialect": engine.dialect.name, "database": db_name}


# ====================================================================== multi-database
SYSTEM_DBS = {"postgres", "template0", "template1", "information_schema", "mysql", "performance_schema", "sys",
              "master", "tempdb", "model", "msdb", "rdsadmin", "azure_maintenance", "azure_sys"}

DISCOVERY_SQL = {
    "postgresql": "SELECT datname FROM pg_database WHERE NOT datistemplate AND datallowconn ORDER BY 1",
    "mysql": "SHOW DATABASES",
    "mariadb": "SHOW DATABASES",
    "mssql": "SELECT name FROM sys.databases WHERE database_id > 4 ORDER BY 1",
    "snowflake": "SHOW DATABASES",
    "redshift": "SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY 1",
}


def discover_databases(server_url: str) -> list[str]:
    """List the databases on a server (Postgres, MySQL/MariaDB, SQL Server, Snowflake, Redshift)."""
    engine = create_engine(server_url)
    sql = DISCOVERY_SQL.get(engine.dialect.name)
    if not sql:
        raise ValueError(f"Database discovery isn't supported for '{engine.dialect.name}'. "
                         "List the connection URLs one per line instead.")
    with engine.connect() as conn:
        rows = conn.execute(text(sql)).fetchall()
    engine.dispose()
    names = [r[1] if engine.dialect.name == "snowflake" else r[0] for r in rows]
    return [n for n in names if str(n).lower() not in SYSTEM_DBS]


def _db_label(url: str) -> str:
    u = create_engine(url).url
    name = u.database or u.host or u.drivername
    return str(name).replace("\\", "/").split("/")[-1].rsplit(".", 1)[0]


def load_sql_multi(urls: list[str] | None = None, server_url: str | None = None, databases: list[str] | None = None,
                   combine: bool = True, row_limit: int = 200_000, max_tables_per_db: int = 40):
    """Connect several databases at once.

    Either pass `urls` (one connection URL per database, any mix of engines), or `server_url` + `databases`
    (names on the same server; empty list = every non-system database found by discovery).
    Tables are named "<database>.<table>" and grouped per database. With `combine`, tables that share a
    name and the same columns in 2+ databases are also stacked into "<table> (all databases)" with a
    `source_database` column, so you can compare databases in a single question.
    """
    targets: list[str] = list(urls or [])
    if server_url:
        base = create_engine(server_url).url
        dbs = databases or discover_databases(server_url)
        targets += [base.set(database=d).render_as_string(hide_password=False) for d in dbs]
    if not targets:
        raise ValueError("Give at least one connection URL or a server URL.")

    frames, warnings, per_db = [], [], {}
    for url in targets:
        label = _db_label(url)
        try:
            f, w, _ = load_sql(url, row_limit=row_limit, max_tables=max_tables_per_db)
        except Exception as e:  # noqa: BLE001
            warnings.append(f"Database '{label}' skipped: {e}")
            continue
        warnings += [f"[{label}] {x}" for x in w]
        per_db[label] = f
        for tname, df, _group, kind in f:
            frames.append((f"{label}.{tname}", df, label, kind))

    if combine and len(per_db) > 1:
        by_name: dict[str, list[tuple[str, pd.DataFrame]]] = {}
        for label, f in per_db.items():
            for tname, df, _g, _k in f:
                by_name.setdefault(tname.lower(), []).append((label, df))
        for tname, parts in by_name.items():
            if len(parts) < 2:
                continue
            cols = [set(map(str.lower, df.columns)) for _, df in parts]
            if all(c == cols[0] for c in cols):
                stacked = pd.concat([df.assign(source_database=label) for label, df in parts], ignore_index=True)
                frames.append((f"{tname} (all databases)", stacked, "All databases", "combined"))
    details = {"databases": list(per_db.keys()), "combined": combine}
    return frames, warnings, details
