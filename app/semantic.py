"""Semantic layer: metric and dimension definitions with synonyms."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import yaml


@dataclass
class Metric:
    name: str
    column: str
    agg: str = "sum"            # sum | mean | count | min | max
    format: str = "number"      # number | currency | percent
    synonyms: list[str] = field(default_factory=list)

    def aggregate(self, s: pd.Series) -> float:
        if len(s) == 0:
            return 0.0
        return float(getattr(s, self.agg)())

    @property
    def additive(self) -> bool:
        """Sums and counts can be split into parts that add up; averages cannot."""
        return self.agg in ("sum", "count")


@dataclass
class Dimension:
    name: str
    column: str
    synonyms: list[str] = field(default_factory=list)


@dataclass
class Dataset:
    name: str
    table: str
    date_column: str | None
    metrics: dict[str, Metric]
    dimensions: dict[str, Dimension]
    default_metric: str
    currency: str = "₹"
    number_style: str = "indian"
    targets: dict | None = None

    @property
    def label(self) -> str:
        return self.name.replace("_", " ")


def load_dataset(path: Path) -> Dataset:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    metrics = {
        k: Metric(name=k, column=v["column"], agg=v.get("agg", "sum"), format=v.get("format", "number"),
                  synonyms=[s.lower() for s in v.get("synonyms", [])] or [k])
        for k, v in raw["metrics"].items()
    }
    dims = {
        k: Dimension(name=k, column=v["column"], synonyms=[s.lower() for s in v.get("synonyms", [])] or [k])
        for k, v in (raw.get("dimensions") or {}).items()
    }
    return Dataset(
        name=raw["dataset"], table=raw.get("table", raw["dataset"]), date_column=raw.get("date_column"),
        metrics=metrics, dimensions=dims, default_metric=raw.get("default_metric", next(iter(metrics))),
        currency=raw.get("currency", "₹"), number_style=raw.get("number_style", "indian"),
        targets=raw.get("targets"),
    )


def auto_dataset(name: str, df: pd.DataFrame) -> Dataset:
    """Build a semantic layer automatically for an uploaded table.

    - first column that parses as dates -> date column
    - numeric columns -> sum metrics
    - text columns with few distinct values -> dimensions
    """
    date_col = None
    for c in df.columns:
        if df[c].dtype == object or str(df[c].dtype).startswith(("str", "string")):
            parsed = pd.to_datetime(df[c], errors="coerce", format="mixed")
            if parsed.notna().mean() > 0.9:
                date_col = c
                break
        elif "datetime" in str(df[c].dtype):
            date_col = c
            break

    metrics: dict[str, Metric] = {}
    dims: dict[str, Dimension] = {}
    for c in df.columns:
        if c == date_col:
            continue
        key = c.strip().lower().replace(" ", "_")
        words = c.lower().replace("_", " ")
        if pd.api.types.is_numeric_dtype(df[c]) and not key.endswith("_id") and key != "id":
            is_rate = any(w in key for w in ("pct", "percent", "rate", "ratio", "avg"))
            metrics[key] = Metric(name=key, column=c, agg="mean" if is_rate else "sum",
                                  format="percent" if is_rate and df[c].max() <= 1 else "number",
                                  synonyms=list({words, key}))
        elif df[c].nunique() <= max(50, len(df) // 20):
            dims[key] = Dimension(name=key, column=c, synonyms=list({words, key}))

    metrics["rows"] = Metric(name="rows", column=df.columns[0], agg="count",
                             synonyms=["rows", "records", "count", "number of records"])
    default = next((m for m in metrics if m != "rows"), "rows")
    return Dataset(name=name, table=name, date_column=date_col, metrics=metrics, dimensions=dims,
                   default_metric=default)
