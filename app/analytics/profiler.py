"""Column profiling: decides what role each column plays (measure, dimension, date, id, text)."""
from __future__ import annotations

import re
import warnings

import numpy as np
import pandas as pd

ID_PAT = re.compile(r"(^id$|_id$|^id_|\bid\b|code$|_key$|^key$|zip|postal|phone|uuid|guid|row ?id|number$|_no$)", re.I)
YEAR_PAT = re.compile(r"(^|_|\b)(year|yr|fy|fiscal.?year)($|_|\b)", re.I)
DATE_NAME_PAT = re.compile(r"(date|time|day|month|period|created|updated|timestamp|_at$|_on$|dt$)", re.I)

PRIMARY_MEASURE_HINTS = ["revenue", "sales", "amount", "gmv", "turnover", "profit", "value",
                         "price", "cost", "spend", "income", "total", "qty", "quantity", "units", "count"]


def _try_parse_dates(s: pd.Series) -> pd.Series | None:
    sample = s.dropna().astype(str).head(500)
    if sample.empty:
        return None
    # pure numbers are not dates (unless column name screams date, handled by caller)
    if sample.str.fullmatch(r"-?\d+(\.\d+)?").mean() > 0.8:
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parsed = pd.to_datetime(sample, errors="coerce", format="mixed")
    if parsed.notna().mean() < 0.9:
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        full = pd.to_datetime(s, errors="coerce", format="mixed")
    try:
        full = full.dt.tz_localize(None)
    except (TypeError, AttributeError):
        pass
    return full


def clean_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Normalise column names, convert date-like and numeric-like text columns."""
    df = df.copy()
    df.columns = [str(c).strip() or f"column_{i}" for i, c in enumerate(df.columns)]
    # de-duplicate names
    seen: dict[str, int] = {}
    cols = []
    for c in df.columns:
        if c in seen:
            seen[c] += 1
            cols.append(f"{c}_{seen[c]}")
        else:
            seen[c] = 0
            cols.append(c)
    df.columns = cols

    for c in df.columns:
        s = df[c]
        if pd.api.types.is_datetime64_any_dtype(s):
            try:
                df[c] = s.dt.tz_localize(None)
            except (TypeError, AttributeError):
                pass
            continue
        if s.dtype == object or pd.api.types.is_string_dtype(s):
            # numeric stored as text, e.g. "$1,234.50" or "12%"
            txt = s.dropna().astype(str).str.strip()
            if len(txt):
                stripped = txt.str.replace(r"[,$€£₹%\s]", "", regex=True)
                num = pd.to_numeric(stripped, errors="coerce")
                if num.notna().mean() > 0.95 and not ID_PAT.search(c):
                    df[c] = pd.to_numeric(s.astype(str).str.replace(r"[,$€£₹%\s]", "", regex=True), errors="coerce")
                    continue
                parsed = _try_parse_dates(s)
                if parsed is not None:
                    df[c] = parsed
    return df


def profile_table(df: pd.DataFrame) -> dict:
    n = len(df)
    cols = {}
    for c in df.columns:
        s = df[c]
        nunique = int(s.nunique(dropna=True))
        nulls = int(s.isna().sum())
        info = {"name": c, "dtype": str(s.dtype), "nunique": nunique, "nulls": nulls}
        if pd.api.types.is_datetime64_any_dtype(s):
            role = "date"
            if s.notna().any():
                info["min"] = str(s.min().date())
                info["max"] = str(s.max().date())
        elif pd.api.types.is_bool_dtype(s):
            role = "dimension"
        elif pd.api.types.is_numeric_dtype(s):
            if YEAR_PAT.search(c) and nunique <= 60:
                role = "dimension"
            elif ID_PAT.search(c) and (nunique > 0.5 * max(n, 1)):
                role = "id"
            elif pd.api.types.is_integer_dtype(s) and nunique <= 7 and n > 50 and \
                    re.search(r"(rating|score|level|tier|grade|stars?|class|priority|rank|segment|flag|^is_|^has_|status|type|code|month|quarter|week|day)", c, re.I):
                role = "dimension"  # e.g. rating 1-5, flags
            else:
                role = "measure"
            if role == "measure" and s.notna().any():
                info["min"] = float(np.nanmin(s.values.astype(float)))
                info["max"] = float(np.nanmax(s.values.astype(float)))
        else:
            txt = s.dropna().astype(str)
            avg_len = txt.str.len().mean() if len(txt) else 0
            if avg_len > 60:
                role = "text"
            elif n > 50 and nunique > 0.9 * n:
                role = "id"
            else:
                role = "dimension"
        info["role"] = role
        if role == "dimension":
            info["top_values"] = [str(v) for v in s.value_counts().head(8).index]
        cols[c] = info

    measures = [c for c, i in cols.items() if i["role"] == "measure"]
    dims = [c for c, i in cols.items() if i["role"] == "dimension"]
    dates = [c for c, i in cols.items() if i["role"] == "date"]
    # order dimensions: useful cardinality first (2..30)
    dims.sort(key=lambda c: (0 if 2 <= cols[c]["nunique"] <= 30 else 1, cols[c]["nunique"]))
    # order dates: prefer names like order_date / date
    dates.sort(key=lambda c: (0 if re.search(r"order|date|created|transaction", c, re.I) else 1, cols[c]["nulls"]))
    return {
        "rows": n,
        "columns": cols,
        "measures": measures,
        "dimensions": dims,
        "dates": dates,
        "primary_measure": pick_primary_measure(measures),
    }


def pick_primary_measure(measures: list[str]) -> str | None:
    if not measures:
        return None
    for hint in PRIMARY_MEASURE_HINTS:
        for m in measures:
            if hint in m.lower():
                return m
    return measures[0]
