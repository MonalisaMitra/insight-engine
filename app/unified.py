"""Unified sources: tables from any connected source, joined into one table that every feature can use.

A unified source is a saved connection of kind "unified". Its rules hold the relationships:
    {"joins": [{"left": {"c": connection id, "t": table}, "right": {...}, "on": [[left column, right column], ...], "how": "left"}], "safe": true}

Totals stay right. When one row matches many (an account with ten deals), a plain join repeats the account's revenue ten times.
With "safe" on, an amount that would repeat is counted once, and when both sides repeat the added table is first rolled up to one
row per key. Prices, rates and percentages are kept on every row, because they are averaged rather than added up.
"""
from __future__ import annotations

import os
import re

import numpy as np
import pandas as pd

HOW = ("left", "inner", "right", "outer")
FLIP = {"left": "right", "right": "left"}
MAX_CELLS = int(os.environ.get("IE_UNIFIED_MAX_CELLS", 4_000_000))
RATE = re.compile(r"price|rate|ratio|percent|pct|%|margin %|score|average|avg|discount|probability|latitude|longitude", re.I)


def ref(d: dict) -> tuple[str, str]:
    return str(d.get("c") or ""), str(d.get("t") or "")


def check(joins: list) -> list[dict]:
    """Validates the relationships and merges rows about the same pair of tables into one multi-column match."""
    out: list[dict] = []
    for j in joins or []:
        left, right, how = j.get("left") or {}, j.get("right") or {}, j.get("how") or "left"
        on = [[str(a), str(b)] for a, b in (j.get("on") or []) if a and b]
        if not all(ref(left)) or not all(ref(right)) or not on:
            raise ValueError("Choose both tables and the matching column on each side.")
        if ref(left) == ref(right):
            raise ValueError("Pick two different tables for each relationship.")
        if how not in HOW:
            raise ValueError("Unknown join type.")
        same = next((o for o in out if {ref(o["left"]), ref(o["right"])} == {ref(left), ref(right)}), None)
        if same:
            same["on"] += on if ref(same["left"]) == ref(left) else [[b, a] for a, b in on]
        else:
            out.append({"left": {"c": left["c"], "t": left["t"]}, "right": {"c": right["c"], "t": right["t"]}, "on": on, "how": how})
    if not out:
        raise ValueError("Add at least one relationship.")
    if len(out) > 15:
        raise ValueError("Use at most 15 relationships in one unified source.")
    return out


def tables_of(joins: list) -> list[tuple[str, str]]:
    return list(dict.fromkeys(r for j in joins for r in (ref(j["left"]), ref(j["right"]))))


def norm(s: pd.Series) -> pd.Series:
    """Values as comparable text: 7, 7.0 and "7" match, and so do "Globex " and "globex". Blanks become missing."""
    if pd.api.types.is_datetime64_any_dtype(s):
        out = s.dt.strftime("%Y-%m-%d" if (s.dropna() == s.dropna().dt.normalize()).all() else "%Y-%m-%d %H:%M:%S")
    elif pd.api.types.is_bool_dtype(s):
        out = s.astype(str).str.lower()
    elif pd.api.types.is_numeric_dtype(s):
        f = s.astype("float64")
        whole = f.notna() & np.isfinite(f) & (f == f.round()) & (f.abs() < 2 ** 53)
        out = f.map(repr).astype(object)
        out[whole] = f[whole].astype("int64").astype(str)
    else:
        out = s.astype(str).str.strip().str.casefold().str.replace(r"^(-?\d+)\.0+$", r"\1", regex=True)
    out = out.astype(object)
    return out.mask(s.isna() | (out == ""), None)


def _keys(df: pd.DataFrame, cols: list[str], tag: str) -> tuple[pd.Series, pd.Series]:
    """(key per row, whether it is usable). A row with a missing key gets a key of its own, so it can never match."""
    parts = [norm(df[c]) for c in cols]
    ok = pd.Series(True, index=df.index)
    for p in parts:
        ok &= p.notna()
    key = parts[0].astype(str)
    for p in parts[1:]:
        key = key + "\x1f" + p.astype(str)
    return key.where(ok, pd.Series([f"\x00{tag}{i}" for i in range(len(df))], index=df.index)), ok


def _roll_up(df: pd.DataFrame, key: pd.Series, amounts: list[str]) -> pd.DataFrame:
    """One row per key: amounts are added, other numbers averaged, dates take the latest, text keeps a shared value or 'Multiple'."""
    g = df.groupby(key.values, sort=False)
    out = {}
    for c in df.columns:
        s = df[c]
        if c in amounts:
            out[c] = g[c].sum(min_count=1)
        elif pd.api.types.is_bool_dtype(s) or not (pd.api.types.is_numeric_dtype(s) or pd.api.types.is_datetime64_any_dtype(s)):
            first, many = g[c].first(), g[c].nunique() > 1
            out[c] = first.astype(object).mask(many, "Multiple")
        else:
            out[c] = g[c].max() if pd.api.types.is_datetime64_any_dtype(s) else g[c].mean()
    return pd.DataFrame(out)


def _short(t: str) -> str:
    return re.sub(r"\s*\(data source\)$", "", t).split(" / ")[-1].split(".")[-1].strip() or t


def build(joins: list, find, safe: bool = True) -> dict:
    """find((connection id, table)) -> catalog.Table. Returns {df, synonyms, directions, notes, steps}."""
    joins = check(joins)
    start = ref(joins[0]["left"])
    todo, notes, steps = list(joins), [], []
    names: dict[tuple, dict] = {}                       # table -> {its column: column in the result}
    synonyms: dict[str, str] = {}
    directions: dict[str, int] = {}
    amounts: list[str] = []

    def table(r):
        t = find(r)
        if t is None:
            raise ValueError(f"The table '{r[1]}' is not available. Its connection may still be loading, or it was removed.")
        return t

    def adopt(r, t, rename):
        names[r] = rename
        for term, col in (t.synonyms or {}).items():
            if col in rename:
                synonyms.setdefault(term, rename[col])
        for col, d in (t.directions or {}).items():
            if col in rename:
                directions[rename[col]] = d

    t0 = table(start)
    cur = t0.df.reset_index(drop=True).copy()
    adopt(start, t0, {c: c for c in cur.columns})
    amounts += [m for m in t0.profile.get("measures", []) if not RATE.search(m)]

    while todo:
        j = next((x for x in todo if (ref(x["left"]) in names) or (ref(x["right"]) in names)), None)
        if j is None:
            raise ValueError(f"'{todo[0]['left']['t']}' and '{todo[0]['right']['t']}' are not connected to the other tables. Add a relationship that links them.")
        todo.remove(j)
        a, b, on, how = ref(j["left"]), ref(j["right"]), j["on"], j["how"]
        if a in names and b in names:
            raise ValueError(f"'{a[1]}' and '{b[1]}' are already connected through other tables. Remove one of the relationships.")
        if a not in names:                               # written the other way round: same join, sides swapped
            a, b, on, how = b, a, [[y, x] for x, y in on], FLIP.get(how, how)
        t = table(b)
        right = t.df.reset_index(drop=True)
        for x, y in on:
            if x not in names[a]:
                raise ValueError(f"'{a[1]}' has no column '{x}'.")
            if y not in right.columns:
                raise ValueError(f"'{b[1]}' has no column '{y}'.")
        lcols, rcols = [names[a][x] for x, _ in on], [y for _, y in on]
        kl, okl = _keys(cur, lcols, "l")
        kr, okr = _keys(right, rcols, "r")
        r_amounts = [m for m in t.profile.get("measures", []) if not RATE.search(m) and m not in rcols]
        dl, dr = bool(kl[okl].duplicated().any()), bool(kr[okr].duplicated().any())
        lset, rset = set(kl[okl]), set(kr[okr])
        ml, mr = float(kl[okl].isin(rset).sum()) / max(len(cur), 1), float(kr[okr].isin(lset).sum()) / max(len(right), 1)
        if not lset & rset:
            raise ValueError(f"No values match between {a[1]} › {', '.join(x for x, _ in on)} and {b[1]} › {', '.join(rcols)}. Choose columns that hold the same values.")
        if safe and dl and dr:
            right = _roll_up(right, kr, r_amounts)
            kr = pd.Series(right.index.astype(str), index=range(len(right)))
            right = right.reset_index(drop=True)
            notes.append(f"{_short(b[1])} was rolled up to one row per {', '.join(rcols)}, because the values repeat in both tables.")
        cl, cr = kl.value_counts(), kr.value_counts()
        both = cl.index.intersection(cr.index)
        rows = int((cl[both] * cr[both]).sum())
        rows += int(cl.drop(both).sum()) if how in ("left", "outer") else 0
        rows += int(cr.drop(both).sum()) if how in ("right", "outer") else 0
        width = cur.shape[1] + right.shape[1]
        if rows * width > MAX_CELLS:
            raise ValueError(f"Joining {a[1]} with {b[1]} would create {rows:,} rows, which is too many for this server. "
                             "Match on a more specific column, or use Matching rows only.")
        rename, taken = {}, set(cur.columns)
        for c in right.columns:
            n = c if c not in taken else f"{c} ({_short(b[1])})"
            k = 2
            while n in taken:
                n, k = f"{c} ({_short(b[1])} {k})", k + 1
            rename[c] = n
            taken.add(n)
        right = right.rename(columns=rename)
        cur["\x00k"], cur["\x00l"] = kl.values, np.arange(len(cur))
        right["\x00k"], right["\x00r"] = kr.values, np.arange(len(right))
        cur = cur.merge(right, on="\x00k", how=how, sort=False)
        if safe:
            for marker, cols in (("\x00l", amounts), ("\x00r", [rename[m] for m in r_amounts])):
                rep = cur[marker].notna() & cur[marker].duplicated()
                hit = [c for c in cols if c in cur.columns and rep.any() and cur.loc[rep, c].notna().any()]
                for c in hit:
                    cur[c] = cur[c].astype("float64").mask(rep)
                if hit:
                    notes.append(f"{', '.join(hit[:4])}{' and others' if len(hit) > 4 else ''} would repeat after joining {_short(b[1])}, so each amount is counted once.")
        for lc, rc in zip(lcols, rcols):                 # the matched column appears once
            rn = rename[rc]
            if how in ("right", "outer"):
                cur[lc] = cur[lc].where(cur[lc].notna(), cur[rn])
            cur = cur.drop(columns=rn)
            rename[rc] = lc
            if rc.lower() != lc.lower():
                synonyms.setdefault(rc.lower(), lc)
        cur = cur.drop(columns=["\x00k", "\x00l", "\x00r"])
        adopt(b, t, rename)
        amounts += [rename[m] for m in r_amounts if rename[m] not in lcols]
        steps.append({"left": a[1], "right": b[1], "how": how, "on": on, "left_matched": round(ml, 4), "right_matched": round(mr, 4), "rows": len(cur)})
        if len(cur) == 0:
            raise ValueError(f"No rows are left after joining {b[1]}. Try All rows from the first table.")
    return {"df": cur, "synonyms": {k: v for k, v in synonyms.items() if v in cur.columns}, "directions": directions, "notes": notes, "steps": steps}


# ------------------------------------------------------------------ suggested relationships
_TAIL = re.compile(r"(id|key|code|no|num|number|name)$")


def _stem(c: str) -> str:
    s = re.sub(r"[^a-z0-9]", "", c.lower())
    return _TAIL.sub("", s) or s


def suggest(tables: list, limit: int = 12) -> list[dict]:
    """tables: [((connection id, table), catalog.Table)]. Finds columns that share values, best matches first."""
    cand = []
    for r, t in tables[:30]:
        for c, info in t.profile.get("columns", {}).items():
            if info["role"] not in ("id", "dimension") or info["nunique"] < 2 or c not in t.df:
                continue
            vals = pd.unique(norm(t.df[c].dropna()))[:20000]
            cand.append((r, c, set(vals), info["nunique"] >= 0.98 * max(1, len(t.df) - info["nulls"])))
    best: dict[tuple, dict] = {}
    for i, (ra, ca, va, ua) in enumerate(cand):
        for rb, cb, vb, ub in cand[i + 1:]:
            if ra == rb or not va or not vb:
                continue
            full = re.sub(r"\W|_", "", ca.lower()) == re.sub(r"\W|_", "", cb.lower())
            alike = full or (_stem(ca) == _stem(cb) and len(_stem(ca)) > 2)
            small = min(len(va), len(vb))
            if not alike and small < 15:
                continue
            share = len(va & vb) / small
            if share < (0.3 if alike else 0.8):
                continue
            score = share + (0.5 if full else 0.3 if alike else 0) + (0.5 if ua or ub else 0) + min(small, 200) / 1000
            key = tuple(sorted((ra, rb)))
            if key not in best or best[key]["score"] < score:
                l, r, on = (ra, rb, [ca, cb]) if not (ua and not ub) else (rb, ra, [cb, ca])      # detail table first
                best[key] = {"left": {"c": l[0], "t": l[1]}, "right": {"c": r[0], "t": r[1]}, "on": [on], "how": "left",
                             "match": round(share, 3), "score": round(score, 3)}
    return sorted(best.values(), key=lambda x: -x["score"])[:limit]
