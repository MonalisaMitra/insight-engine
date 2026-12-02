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
