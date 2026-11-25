"""DuckDB store: one place where every source lives as a table."""
from __future__ import annotations

import logging
import re
from datetime import date

import duckdb
import pandas as pd
import yaml

from .config import SEMANTIC_DIR, SOURCES_FILE
from .connectors import load_source
from .semantic import Dataset, auto_dataset, load_dataset

log = logging.getLogger(__name__)
_SAFE = re.compile(r"[^a-z0-9_]")


def safe_name(name: str) -> str:
    n = _SAFE.sub("_", name.strip().lower())
    return n if n and not n[0].isdigit() else f"t_{n}"


class Store:
    def __init__(self) -> None:
        self.con = duckdb.connect(":memory:")
        self.datasets: dict[str, Dataset] = {}
        self.source_status: dict[str, str] = {}
        self._values: dict[tuple[str, str], list[str]] = {}

    # ---------- loading ----------
    def load_config(self) -> None:
        cfg = yaml.safe_load(SOURCES_FILE.read_text(encoding="utf-8")) or {}
        for src in cfg.get("sources") or []:
            try:
                df = load_source(src)
                self.register_table(src["name"], df)
                self.source_status[src["name"]] = f"ok ({len(df):,} rows, {src.get('type', 'csv')})"
            except Exception as e:  # keep going if one source fails
                log.warning("Source %s failed: %s", src.get("name"), e)
                self.source_status[src["name"]] = f"failed: {e}"
        for path in sorted(SEMANTIC_DIR.glob("*.yaml")):
            ds = load_dataset(path)
            if self.has_table(ds.table):
                self.datasets[ds.name] = ds

    def register_table(self, name: str, df: pd.DataFrame) -> str:
        name = safe_name(name)
        self.con.register("_incoming", df)
        self.con.execute(f'CREATE OR REPLACE TABLE "{name}" AS SELECT * FROM _incoming')
        self.con.unregister("_incoming")
        self._values = {k: v for k, v in self._values.items() if k[0] != name}
        return name

    def add_uploaded(self, name: str, df: pd.DataFrame) -> Dataset:
        table = self.register_table(name, df)
        ds = auto_dataset(table, df)
        self.datasets[ds.name] = ds
        self.source_status[table] = f"ok ({len(df):,} rows, upload)"
        return ds

    def has_table(self, table: str) -> bool:
        q = "SELECT count(*) FROM information_schema.tables WHERE table_name = ?"
        return self.con.execute(q, [table]).fetchone()[0] > 0

    # ---------- reading ----------
    def distinct_values(self, ds: Dataset, dim: str) -> list[str]:
        key = (ds.table, dim)
        if key not in self._values:
            col = ds.dimensions[dim].column
            rows = self.con.execute(
                f'SELECT DISTINCT CAST("{col}" AS VARCHAR) FROM "{ds.table}" WHERE "{col}" IS NOT NULL LIMIT 500'
            ).fetchall()
            self._values[key] = [r[0] for r in rows]
        return self._values[key]

    def date_range(self, ds: Dataset) -> tuple[date, date] | None:
        if not ds.date_column:
            return None
        lo, hi = self.con.execute(
            f'SELECT MIN(CAST("{ds.date_column}" AS DATE)), MAX(CAST("{ds.date_column}" AS DATE)) FROM "{ds.table}"'
        ).fetchone()
        return lo, hi

    def rows(self, ds: Dataset, start: date | None = None, end: date | None = None,
             filters: dict[str, list[str]] | None = None) -> pd.DataFrame:
        """Fetch rows (with a parsed '_date' column) for a period and filters."""
        where, params = [], []
        if ds.date_column and start:
            where.append(f'CAST("{ds.date_column}" AS DATE) >= ?')
            params.append(start)
        if ds.date_column and end:
            where.append(f'CAST("{ds.date_column}" AS DATE) <= ?')
            params.append(end)
        for dim, values in (filters or {}).items():
            col = ds.dimensions[dim].column
            where.append(f'CAST("{col}" AS VARCHAR) IN ({",".join("?" * len(values))})')
            params.extend(values)
        sql = f'SELECT * FROM "{ds.table}"' + (f" WHERE {' AND '.join(where)}" if where else "")
        df = self.con.execute(sql, params).df()
        if ds.date_column and len(df):
            df["_date"] = pd.to_datetime(df[ds.date_column])
        return df

    def table(self, name: str) -> pd.DataFrame:
        return self.con.execute(f'SELECT * FROM "{safe_name(name)}"').df()
