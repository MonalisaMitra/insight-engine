"""Uploaded files: CSV, TSV, Excel (every sheet), JSON, Parquet."""
from __future__ import annotations

import io
import json
import os

import pandas as pd


def _json_to_df(raw: bytes | str) -> pd.DataFrame:
    data = json.loads(raw)
    if isinstance(data, dict):
        # pick the biggest list inside the object (typical API envelope: {"data": [...]})
        lists = {k: v for k, v in data.items() if isinstance(v, list)}
        if lists:
            data = max(lists.values(), key=len)
        else:
            data = [data]
    return pd.json_normalize(data)


def load_file(filename: str, content: bytes, row_limit: int = 500_000):
    base, ext = os.path.splitext(filename)
    ext = ext.lower()
    frames, warnings = [], []
    if ext in (".csv", ".txt"):
        df = pd.read_csv(io.BytesIO(content), sep=None, engine="python", nrows=row_limit)
        frames.append((base, df, base, "file"))
    elif ext == ".tsv":
        frames.append((base, pd.read_csv(io.BytesIO(content), sep="\t", nrows=row_limit), base, "file"))
    elif ext in (".xlsx", ".xlsm", ".xls"):
        sheets = pd.read_excel(io.BytesIO(content), sheet_name=None)
        for sheet, df in sheets.items():
            name = base if len(sheets) == 1 else f"{base} - {sheet}"
            frames.append((name, df.head(row_limit), base, "sheet"))
    elif ext == ".json":
        frames.append((base, _json_to_df(content).head(row_limit), base, "file"))
    elif ext == ".parquet":
        frames.append((base, pd.read_parquet(io.BytesIO(content)).head(row_limit), base, "file"))
    else:
        raise ValueError(f"Unsupported file type '{ext}'. Use CSV, TSV, Excel, JSON or Parquet.")
    return frames, warnings, {"file": filename}
