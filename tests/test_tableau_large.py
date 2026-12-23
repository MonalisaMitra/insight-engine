"""Large Tableau data sources are summarised, never cut off: checked against a simulated source that really groups its rows."""
import os
import tempfile

os.environ.setdefault("IE_DATA_DIR", tempfile.mkdtemp(prefix="ie_test_"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

from app import tableau_cloud as T  # noqa: E402
from app.catalog import share_text  # noqa: E402

N = 60_000


class Source:
    """Groups like Tableau does, and refuses answers above `refuse` rows."""

    def __init__(self, refuse, stats=True, roles=True, slow=0):
        r = np.random.default_rng(1)
        self.df = pd.DataFrame({"Order ID": [f"O{i}" for i in range(N)], "Customer Name": [f"C{i}" for i in r.integers(0, 9000, N)],
                                "City": [f"T{i}" for i in r.integers(0, 40, N)], "Outlet": [f"L{i}" for i in r.integers(0, 6, N)],
                                "Order Date": pd.Timestamp("2025-01-01") + pd.to_timedelta(r.integers(0, 700, N), "D"), "Sales": r.integers(1, 500, N).astype(float)})
        self.refuse, self.stats, self.roles, self.log, self.slow = refuse, stats, roles, [], slow

    def tool(self, name, datasourceLuid, query=None, limit=None, seconds=120):
        assert 0 < seconds <= 120
        if name == "get-datasource-metadata":
            types = {"Order Date": "DATE", "Sales": "REAL"}
            return {"fieldGroups": [{"fields": [{"name": c, "dataType": types.get(c, "STRING"), "columnClass": "COLUMN",
                                                 **({"role": "MEASURE" if c == "Sales" else "DIMENSION"} if self.roles else {})} for c in self.df]
                                    + [{"name": "Rank", "dataType": "REAL", "columnClass": "TABLE_CALCULATION"}]}]}
        fs, d, keys, aggs = query["fields"], self.df, {}, {}
        self.log.append(fs)
        assert all(f["fieldCaption"] in d for f in fs)
        if self.slow and len({f["fieldCaption"] for f in fs if not f.get("function") and f["fieldCaption"] != "Sales"}) >= self.slow:
            raise T.TooSlow("no answer")
        for f in fs:
            c, fn = f["fieldCaption"], f.get("function")
            out = f.get("fieldAlias") or (f"SUM({c})" if c == "Sales" else c)
            if fn in ("COUNTD", "COUNT"):
                aggs[out] = (c, "nunique" if fn == "COUNTD" else "count")
            elif c == "Sales":
                aggs[out] = (c, "sum")
            else:
                keys[out] = d[c].dt.to_period("M").dt.start_time if fn == "TRUNC_MONTH" else d[c]
        if aggs and not self.stats and any(a[1] == "nunique" for a in aggs.values()):
            raise ValueError("COUNTD is not supported")
        if not keys:
            return {"data": [{o: d[c].agg(a) for o, (c, a) in aggs.items()}]}
        g = d.groupby(list(keys.values()), observed=True).agg(**aggs)
        g.index.names = list(keys)
        g = g.reset_index()
        if min(len(g), limit) > self.refuse:
            raise ValueError("The query result is too large to process. Try modifying your query to reduce the return size.")
        return {"data": g.head(limit).to_dict("records")}


@pytest.mark.parametrize("stats", [True, False])
@pytest.mark.parametrize("roles", [True, False])
@pytest.mark.parametrize("refuse", [10 ** 9, 20_000, 3_000, 30])
def test_totals_survive(refuse, stats, roles):
    src = Source(refuse, stats, roles)
    df, note = T._datasource(src, "x", T.ROW_LIMIT)
    assert "summary" in note and "Order ID" in note and "Order ID" not in df
    assert df["Sales"].sum() == pytest.approx(src.df["Sales"].sum()) and df["Records"].sum() == N     # nothing cut off
    assert "Order Date" in df and df.size <= T.MAX_CELLS * 1.1 and len(src.log) <= 8
    if refuse > 3000:
        assert "Outlet" in df and "City" in df


def test_a_slow_source_still_gives_a_summary():
    src = Source(10 ** 9, slow=2)                          # anything grouped by two or more categories never answers
    df, note = T._datasource(src, "x", T.ROW_LIMIT)
    assert df["Sales"].sum() == src.df["Sales"].sum() and "Outlet" in df and "summary" in note and len(src.log) <= 5
    src = Source(10 ** 9, slow=0)
    src.tool = lambda name, **k: Source.tool(src, name, **k) if "metadata" in name else (_ for _ in ()).throw(T.TooSlow("x"))
    with pytest.raises(ValueError, match="took too long"):
        T._datasource(src, "x", T.ROW_LIMIT)
    df, _ = T._datasource(src, "x", 500)                   # the Rules step still knows the columns
    assert {"Outlet", "Sales", "Order Date"} <= set(df.columns)


def test_small_source_is_loaded_in_full():
    src = Source(10 ** 9)
    src.df = src.df.head(9000)
    df, note = T._datasource(src, "x", T.ROW_LIMIT)
    assert not note and len(df) == 9000 and "Order ID" in df


def test_rules_step_only_peeks():
    src = Source(1000)
    df, _ = T._datasource(src, "x", 500)
    assert len(df) == 500 and len(src.log) == 1 and "Order ID" in df


def test_share_text_keeps_values():
    df = pd.DataFrame({"a": ["".join(["Ea", "st"]) for _ in range(5)] + [None], "b": [1, 2, 3, 4, 5, 6], "c": [[1]] * 6})
    before = df.copy()
    pd.testing.assert_frame_equal(share_text(df), before)
