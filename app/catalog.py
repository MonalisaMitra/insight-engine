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


class Catalog:
    def __init__(self) -> None:
        self.tables: dict[str, Table] = {}
        self.sources: dict[str, Source] = {}
        self._lock = threading.Lock()

    def add_source(self, name: str, type_: str, frames: list[tuple[str, pd.DataFrame, str, str]],
                   details: dict | None = None, warnings: list[str] | None = None) -> Source:
        """frames: list of (table_name, df, group, kind)."""
        src = Source(id=uuid.uuid4().hex[:8], name=name, type=type_, details=details or {}, warnings=warnings or [])
        with self._lock:
            for tname, df, group, kind in frames:
                if df is None or df.empty:
                    src.warnings.append(f"'{tname}' returned no rows and was skipped.")
                    continue
                key = safe_name(tname)
                base, i = key, 2
                while key in self.tables:
                    key = f"{base} ({i})"
                    i += 1
                df = clean_dataframe(df)
                self.tables[key] = Table(name=key, df=df, source_id=src.id, group=group or name,
                                         kind=kind, profile=profile_table(df))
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


catalog = Catalog()
