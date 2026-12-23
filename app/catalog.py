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
    origin: str = ""         # the table's own name inside its source; `name` may get a suffix to stay unique
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)     # new for every load, so cached results can never be mixed up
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
    space: str = ""                              # whose data this is (see spaces.py)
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
                   rules: dict | None = None, space: str = "") -> Source:
        """frames: list of (table_name, df, group, kind). Re-adding an existing source_id replaces it."""
        if source_id and source_id in self.sources:
            self.remove_source(source_id)
        rules = rules or {}
        src = Source(id=source_id or uuid.uuid4().hex[:8], name=name, type=type_, space=space, details=details or {}, warnings=warnings or [])
        with self._lock:
            for tname, df, group, kind in frames:
                if df is None or df.empty:
                    src.warnings.append(f"'{tname}' returned no rows and was skipped.")
                    continue
                key = safe_name(tname)
                # names only have to be unique among tables one person can see together; other spaces are never hinted at
                taken = {n for sid, n in self.tables if sid == src.id or self.sources.get(sid) is None
                         or space == "*" or self.sources[sid].space in (space, "*")}
                if key in taken and group and not key.startswith(f"{group}."):
                    key = safe_name(f"{group}.{tname}")   # e.g. sales_india.orders next to the demo 'orders'
                base, i = key, 2
                while key in taken:
                    key = f"{base} ({i})"
                    i += 1
                auto_syn = dict(df.attrs.get("ie_synonyms") or {})
                df = share_text(clean_dataframe(df))
                syn = {k: v for k, v in auto_syn.items() if v in df.columns}
                syn |= {str(r["term"]).strip().lower(): r["column"] for r in rules.get("synonyms") or []
                       if r.get("term") and r.get("column") in df.columns and (not r.get("table") or r["table"] == tname)}
                dirs = {r["column"]: (-1 if r.get("direction") == "lower" else 1) for r in rules.get("directions") or []
                        if r.get("column") in df.columns}
                self.tables[(src.id, key)] = Table(name=key, df=df, source_id=src.id, group=group or name, origin=self._origin(src, tname),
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
                self.tables.pop((source_id, t), None)
            return True

    def _origin(self, src: Source, tname: str) -> str:
        used = {self.tables[(src.id, t)].origin for t in src.tables}
        o, i = str(tname), 2
        while o in used:
            o, i = f"{tname} #{i}", i + 1
        return o

    def table(self, source_id: str, name: str) -> Table | None:
        return self.tables.get((source_id, name))

    def find(self, source_id: str, origin: str) -> Table | None:
        """A table by the name it has in its source (stable across reloads)."""
        src = self.sources.get(source_id)
        return next((t for n in src.tables if (t := self.table(source_id, n)) and origin in (t.origin, t.name)), None) if src else None

    def get(self, name: str) -> Table | None:
        """First table with this name in any space. For tools and tests; requests use ScopedCatalog."""
        return next((t for (_, n), t in list(self.tables.items()) if n == name), None)

    def names(self) -> list[str]:
        return [n for _, n in self.tables]

    def groups(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for t in self.tables.values():
            out.setdefault(t.group, []).append(t.name)
        return out

    def to_json(self, only=None) -> list[dict]:
        return [
            {"id": s.id, "name": s.name, "type": s.type, "details": s.details, "warnings": s.warnings,
             "tables": [self.tables[(s.id, t)].summary() for t in s.tables if (s.id, t) in self.tables]}
            for s in list(self.sources.values()) if only is None or s.id in only
        ]


class ScopedCatalog:
    """Read-only view of the catalog limited to some sources (the connections picked for chat)."""

    def __init__(self, base: Catalog, source_ids: set[str] | None):
        self.base = base
        self.ids = source_ids
        self.sources = {k: v for k, v in list(base.sources.items()) if source_ids is None or k in source_ids}
        self.tables = {}
        for (sid, _), t in list(base.tables.items()):
            if source_ids is None or sid in source_ids:
                self.tables[t.name] = t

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
        return self.base.to_json(set(self.sources))


catalog = Catalog()
