"""In-memory data catalog: every connected source contributes one or more tables (pandas DataFrames)."""
from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass, field

import pandas as pd

from .analytics.profiler import clean_dataframe, profile_table


@dataclass
class Table:
    name: str
    df: pd.DataFrame
    source_id: str
    group: str = ""          # database / workbook / file name — lets users ask about a "dashboard"
    kind: str = "table"      # table | view | datasource | sheet | query
    profile: dict = field(default_factory=dict)
    synonyms: dict = field(default_factory=dict)     # business term -> column  (from connection rules)
    directions: dict = field(default_factory=dict)   # column -> +1 higher is better / -1 lower is better

    def summary(self) -> dict:
        p = self.profile
        return {
            "name": self.name, "group": self.group, "kind": self.kind,
            "rows": p.get("rows", 0), "columns": len(self.df.columns),
            "measures": p.get("measures", []), "dimensions": p.get("dimensions", []),
            "dates": p.get("dates", []),
        }


@dataclass
class Source:
    id: str
    name: str
    type: str
    details: dict = field(default_factory=dict)  # never holds secrets
    tables: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def safe_name(name: str) -> str:
    name = re.sub(r"\s+", " ", str(name)).strip()
    return name[:80] or "table"


def share_text(df: pd.DataFrame) -> pd.DataFrame:
    """Repeated words ("East", "Closed Won") are stored once instead of once per row. Values and types don't change."""
    for i, t in enumerate(df.dtypes):
        if t == object:
            col, pool = df.iloc[:, i], {}
            try:
                df.isetitem(i, pd.Series([pool.setdefault(v, v) if type(v) is str else v for v in col], index=df.index, dtype=object))
            except TypeError:
                pass
    return df


class Catalog:
    def __init__(self) -> None:
        self.tables: dict[str, Table] = {}
        self.sources: dict[str, Source] = {}
        self._lock = threading.Lock()

    def add_source(self, name: str, type_: str, frames: list[tuple[str, pd.DataFrame, str, str]],
                   details: dict | None = None, warnings: list[str] | None = None, source_id: str | None = None,
                   rules: dict | None = None) -> Source:
        """frames: list of (table_name, df, group, kind). Re-adding an existing source_id replaces it."""
        if source_id and source_id in self.sources:
            self.remove_source(source_id)
        rules = rules or {}
        src = Source(id=source_id or uuid.uuid4().hex[:8], name=name, type=type_, details=details or {}, warnings=warnings or [])
        with self._lock:
            for tname, df, group, kind in frames:
                if df is None or df.empty:
                    src.warnings.append(f"'{tname}' returned no rows and was skipped.")
                    continue
                key = safe_name(tname)
                if key in self.tables and group and not key.startswith(f"{group}."):
                    key = safe_name(f"{group}.{tname}")   # e.g. sales_india.orders next to the demo 'orders'
                base, i = key, 2
                while key in self.tables:
                    key = f"{base} ({i})"
                    i += 1
                auto_syn = dict(df.attrs.get("ie_synonyms") or {})
                df = share_text(clean_dataframe(df))
                syn = {k: v for k, v in auto_syn.items() if v in df.columns}
                syn |= {str(r["term"]).strip().lower(): r["column"] for r in rules.get("synonyms") or []
                       if r.get("term") and r.get("column") in df.columns and (not r.get("table") or r["table"] == tname)}
                dirs = {r["column"]: (-1 if r.get("direction") == "lower" else 1) for r in rules.get("directions") or []
                        if r.get("column") in df.columns}
                self.tables[key] = Table(name=key, df=df, source_id=src.id, group=group or name,
                                         kind=kind, profile=profile_table(df), synonyms=syn, directions=dirs)
                src.tables.append(key)
            self.sources[src.id] = src
        return src

    def remove_source(self, source_id: str) -> bool:
        with self._lock:
            src = self.sources.pop(source_id, None)
            if not src:
                return False
            for t in src.tables:
                self.tables.pop(t, None)
            return True

    def get(self, name: str) -> Table | None:
        return self.tables.get(name)

    def names(self) -> list[str]:
        return list(self.tables.keys())

    def groups(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for t in self.tables.values():
            out.setdefault(t.group, []).append(t.name)
        return out

    def to_json(self) -> list[dict]:
        return [
            {"id": s.id, "name": s.name, "type": s.type, "details": s.details, "warnings": s.warnings,
             "tables": [self.tables[t].summary() for t in s.tables if t in self.tables]}
            for s in self.sources.values()
        ]


class ScopedCatalog:
    """Read-only view of the catalog limited to some sources (the connections picked for chat)."""

    def __init__(self, base: Catalog, source_ids: set[str] | None):
        self.base = base
        self.ids = source_ids
        self.sources = {k: v for k, v in base.sources.items() if source_ids is None or k in source_ids}
        self.tables = {k: t for k, t in base.tables.items() if source_ids is None or t.source_id in source_ids}

    def get(self, name):
        return self.tables.get(name)

    def names(self):
        return list(self.tables)

    def groups(self):
        out: dict[str, list[str]] = {}
        for t in self.tables.values():
            out.setdefault(t.group, []).append(t.name)
        return out

    def to_json(self):
        return [s for s in self.base.to_json() if s["id"] in self.sources]


catalog = Catalog()
