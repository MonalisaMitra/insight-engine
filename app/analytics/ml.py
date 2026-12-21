"""ML toolkit for the Insights Agent: the right model for each kind of data.

    key_drivers   numeric target  -> regression tournament (Ridge, Random Forest, Gradient Boosting), cross-validated,
                                     permutation importance on held-out folds, direction of each effect
                  category target -> classification tournament (Logistic, Random Forest, Gradient Boosting),
                                     balanced accuracy, permutation importance, which values push the outcome
    segments      entities (customers, accounts, products) -> RFM or behaviour features, K-Means with the number of
                                     segments chosen by silhouette score, named and sized by value
    anomalies     time series -> robust residual z-scores (rolling median / MAD); records -> Isolation Forest
    forecast      time series -> backtested model tournament from forecasting.py with honest 80% ranges
    data_health   completeness, duplicates, date coverage

Every function returns plain dicts (JSON-safe), including a short `findings` list in business language, `model`
metadata (what ran and how accurate it was on held-out data) and optional `charts` in the app's chart format.
"""
from __future__ import annotations

import re
import warnings

import numpy as np
import pandas as pd

from .common import GRAIN_RULE, fmt, is_pct_col, period_label, time_series  # noqa: F401  (re-exported)

MAX_ROWS = 15_000
RNG = 42
ENTITY_HINT = re.compile(r"customer|client|account|company|buyer|member|user|product|sku|item|store|vendor|supplier|"
                         r"partner|dealer|patient|student|employee|name", re.I)
GOOD_CLASS = re.compile(r"^(won|closed won|yes|true|1|converted|retained|active|paid|success)$", re.I)


# ------------------------------------------------------------------ helpers
def _lbl(c: str) -> str:
    return str(c).replace("_", " ")


def entity_noun(c: str) -> str:
    """customer_name -> customers, Account -> accounts, product_id -> products."""
    w = re.sub(r"[\s_]*(name|id|code|key|no|number)$", "", str(c), flags=re.I).replace("_", " ").strip().lower() or _lbl(c)
    if w.endswith("y") and not w.endswith(("ay", "ey", "oy", "uy")):
        return w[:-1] + "ies"
    return w if w.endswith("s") else w + "s"


def _sample(df: pd.DataFrame, n: int = MAX_ROWS) -> pd.DataFrame:
    return df.sample(n, random_state=RNG) if len(df) > n else df


def _bar(title, labels, values, name, pct=False):
    return {"type": "hbar" if len(labels) > 6 else "bar", "title": title, "labels": [str(x) for x in labels],
            "series": [{"name": name, "data": [None if pd.isna(v) else float(v) for v in values]}],
            "format": "percent" if pct else "number"}


def resolve_column(table, name: str | None, roles: tuple[str, ...]) -> str | None:
    """Match a column name loosely (case, spaces, synonyms)."""
    if not name:
        return None
    prof = table.profile or {}
    cols = [c for c, i in prof.get("columns", {}).items() if i["role"] in roles] or list(table.df.columns)
    key = re.sub(r"[\s_]+", "", str(name).lower())
    syn = (table.synonyms or {}).get(str(name).lower())
    if syn in cols:
        return syn
    for c in cols:
        if re.sub(r"[\s_]+", "", c.lower()) == key:
            return c
    for c in cols:
        if key and key in re.sub(r"[\s_]+", "", c.lower()):
            return c
    return None


def _date_col(table, date_col: str | None = None) -> str | None:
    dates = (table.profile or {}).get("dates", [])
    c = resolve_column(table, date_col, ("date",)) if date_col else None
    if c:
        return c
    for d in dates:   # prefer order/created/close dates over ship/modified dates
        if re.search(r"order|created|close|date|day|month|period", d, re.I) and not re.search(r"ship|modif|update", d, re.I):
            return d
    return dates[0] if dates else None


def _grain(dates: pd.Series) -> str:
    span = (dates.max() - dates.min()).days if len(dates) else 0
    uniq = dates.dt.normalize().nunique()
    if uniq <= 40 or span > 2 * 365:
        return "M"
    return "W" if span > 120 else "D"


# ------------------------------------------------------------------ data health
def data_health(table) -> dict:
    df, prof = table.df, table.profile or {}
    nulls = (df.isna().mean() * 100).sort_values(ascending=False)
    dup = int(df.duplicated().sum())
    findings = []
    bad = nulls[nulls > 20]
    if len(bad):
        findings.append(f"{len(bad)} column(s) are more than 20% empty: " + ", ".join(f"{_lbl(c)} ({v:.0f}%)" for c, v in bad.head(4).items()))
    if dup:
        findings.append(f"{dup:,} duplicate rows ({dup / max(len(df), 1):.1%}) — totals may be overstated.")
    d = _date_col(table)
    cover = None
    if d:
        s = df[d].dropna()
        if len(s):
            cover = f"{s.min():%d %b %Y} to {s.max():%d %b %Y}"
    if not findings:
        findings.append("Data looks complete: no heavily empty columns and no duplicate rows.")
    return {"table": table.name, "rows": len(df), "columns": len(df.columns), "duplicate_rows": dup, "date_coverage": cover,
            "measures": prof.get("measures", []), "dimensions": prof.get("dimensions", []), "dates": prof.get("dates", []),
            "emptiest_columns": {c: round(float(v), 1) for c, v in nulls.head(5).items() if v > 0},
            "findings": findings, "model": {"name": "Profiling", "detail": "completeness, duplicates, coverage"}}


# ------------------------------------------------------------------ key drivers
def _features(table, target: str, df: pd.DataFrame, max_card: int = 40) -> tuple[list[str], list[str]]:
    prof = table.profile or {}
    num = [c for c in prof.get("measures", []) if c != target and df[c].notna().mean() > 0.5]
    cat = [c for c in prof.get("dimensions", []) if c != target and 2 <= df[c].nunique() <= max_card]
    # drop near-copies of the target (e.g. an amount in another currency): they would "explain" it trivially
    if target in prof.get("measures", []):
        y = df[target]
        num = [c for c in num if abs(df[c].corr(y, method="spearman") or 0) < 0.97]
    return num, cat


def _design(df: pd.DataFrame, num: list[str], cat: list[str], date: str | None):
    X = pd.DataFrame(index=df.index)
    for c in num:
        X[c] = pd.to_numeric(df[c], errors="coerce")
    for c in cat:
        X[c] = df[c].astype(str).fillna("(blank)")
    if date:
        d = pd.to_datetime(df[date], errors="coerce")
        X["month of year"] = d.dt.month.astype("float")
        X["day of week"] = d.dt.dayofweek.astype("float")
    return X


def key_drivers(table, target: str | None = None, date_col: str | None = None) -> dict:
    """What moves `target` (a measure, or a category such as Won/Lost)."""
    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor, RandomForestClassifier, RandomForestRegressor
    from sklearn.impute import SimpleImputer
    from sklearn.inspection import permutation_importance
    from sklearn.linear_model import LogisticRegression, RidgeCV
    from sklearn.model_selection import KFold, StratifiedKFold, cross_val_score, train_test_split
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler

    prof = table.profile or {}
    tgt = resolve_column(table, target, ("measure", "dimension")) or prof.get("primary_measure")
    if not tgt:
        return {"error": "No numeric measure or outcome column to explain."}
    df = _sample(table.df.dropna(subset=[tgt]), 3000)   # small hosts (Render free) have a fraction of a CPU
    is_class = tgt in prof.get("dimensions", []) or not pd.api.types.is_numeric_dtype(df[tgt])
    if is_class:
        vc = df[tgt].astype(str).value_counts()
        if len(vc) > 10:
            return {"error": f"'{tgt}' has {len(vc)} values; pick a measure or an outcome with 10 values or fewer."}
        keep = vc[vc >= 15].index
        df = df[df[tgt].astype(str).isin(keep)]
        y = df[tgt].astype(str)
        if y.nunique() < 2:
            return {"error": f"'{tgt}' has only one value with enough rows."}
    else:
        y = pd.to_numeric(df[tgt], errors="coerce")
    date = _date_col(table, date_col)
    num, cat = _features(table, tgt, df)
    if not num and not cat:
        return {"error": f"No other columns to explain '{tgt}' with."}
    X = _design(df, num, cat, date)
    num_all = num + [c for c in ("month of year", "day of week") if c in X]
    if len(X) < 60:
        return {"error": "Too few rows (need at least 60) for a reliable driver model."}

    pre_tree = ColumnTransformer([("n", SimpleImputer(strategy="median"), num_all),
                                  ("c", OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=-1), cat)])
    pre_lin = ColumnTransformer([("n", make_pipeline(SimpleImputer(strategy="median"), StandardScaler()), num_all),
                                 ("c", OneHotEncoder(handle_unknown="ignore", min_frequency=5), cat)])
    cat_mask = [False] * len(num_all) + [True] * len(cat)
    if is_class:
        models = {"Logistic regression": make_pipeline(pre_lin, LogisticRegression(max_iter=600, class_weight="balanced")),
                  "Random forest": make_pipeline(pre_tree, RandomForestClassifier(60, max_depth=12, min_samples_leaf=5, n_jobs=-1,
                                                                                    class_weight="balanced", random_state=RNG)),
                  "Gradient boosting": make_pipeline(pre_tree, HistGradientBoostingClassifier(
                      max_iter=90, learning_rate=0.12, categorical_features=cat_mask or None, class_weight="balanced",
                      random_state=RNG))}
        cv, scoring, metric = StratifiedKFold(3, shuffle=True, random_state=RNG), "balanced_accuracy", "balanced accuracy"
    else:
        models = {"Linear (ridge)": make_pipeline(pre_lin, RidgeCV(alphas=np.logspace(-2, 3, 12))),
                  "Random forest": make_pipeline(pre_tree, RandomForestRegressor(60, max_depth=12, min_samples_leaf=5, n_jobs=-1, random_state=RNG)),
                  "Gradient boosting": make_pipeline(pre_tree, HistGradientBoostingRegressor(
                      max_iter=90, learning_rate=0.12, categorical_features=cat_mask or None, random_state=RNG))}
        cv, scoring, metric = KFold(3, shuffle=True, random_state=RNG), "r2", "R²"
    board = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name, m in models.items():
            try:
                s = cross_val_score(m, X, y, cv=cv, scoring=scoring, n_jobs=1)
                board.append({"model": name, "score": float(np.mean(s)), "spread": float(np.std(s))})
            except Exception as e:  # noqa: BLE001
                board.append({"model": name, "score": None, "error": str(e)[:120]})
    ok = [b for b in board if b["score"] is not None]
    if not ok:
        return {"error": "The driver models could not be trained on this data."}
    best = max(ok, key=lambda b: b["score"])
    m = models[best["model"]]
    strat = y if is_class else None
    Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.25, random_state=RNG, stratify=strat)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        m.fit(Xtr, ytr)
        Xp, yp = (Xte.iloc[:600], yte.iloc[:600])
        pi = permutation_importance(m, Xp, yp, n_repeats=2, random_state=RNG, scoring=scoring, n_jobs=1)
    imp = pd.Series(np.clip(pi.importances_mean, 0, None), index=X.columns)
    total = imp.sum()
    imp = (imp / total * 100 if total > 0 else imp).sort_values(ascending=False)
    imp = imp[imp >= 1].head(8)

    pos_class = None
    if is_class:
        classes = list(y.value_counts().index)
        pos_class = next((c for c in classes if GOOD_CLASS.match(c)), classes[-1] if len(classes) == 2 else classes[0])
        outcome = (df[tgt].astype(str) == pos_class).astype(float)
        base = outcome.mean()
    else:
        outcome, base = y, y.mean()
    pct_t = (not is_class) and is_pct_col(tgt, df[tgt])
    show = (lambda v: f"{v:.0%}") if is_class else (lambda v: fmt(v, pct_t))
    what = f"{pos_class} rate" if is_class else f"average {_lbl(tgt)}"
    drivers = []
    for f, share in imp.items():
        d = {"feature": f, "importance_pct": round(float(share), 1)}
        if f in cat:
            g = outcome.groupby(df[f].astype(str)).agg(["mean", "size"])
            g = g[g["size"] >= max(10, len(df) * 0.01)].sort_values("mean")
            if len(g) >= 2:
                lo, hi = g.index[0], g.index[-1]
                d["effect"] = (f"{what} is highest for {hi} ({show(g['mean'].iloc[-1])}) and lowest for {lo} "
                               f"({show(g['mean'].iloc[0])}), against {show(base)} overall")
        else:
            xv = X[f]
            if xv.nunique() > 4:
                q1, q3 = xv.quantile([0.25, 0.75])
                lo_m, hi_m = outcome[xv <= q1].mean(), outcome[xv >= q3].mean()
                if pd.notna(lo_m) and pd.notna(hi_m):
                    d["direction"] = "up" if hi_m > lo_m else "down"
                    d["effect"] = (f"when {_lbl(f)} is high (top quarter) {what} is {show(hi_m)}, vs {show(lo_m)} "
                                   f"when it is low (bottom quarter)")
        drivers.append(d)
    if is_class:
        quality = "strong" if best["score"] > 0.8 else "useful" if best["score"] > 0.65 else "weak"
    else:
        quality = "strong" if best["score"] > 0.6 else "useful" if best["score"] > 0.3 else "weak"
    findings = [f"{best['model']} explains {_lbl(tgt)} best ({metric} {best['score']:.2f} on held-out data — a {quality} model)."]
    findings += [f"#{i + 1} driver: {_lbl(d['feature'])} ({d['importance_pct']:.0f}% of explained impact)"
                 + (f" — {d['effect']}." if d.get("effect") else ".") for i, d in enumerate(drivers[:4])]
    if quality == "weak":
        findings.append("Treat these drivers as directional: most of the variation comes from factors not in the data.")
    chart = _bar(f"What drives {_lbl(tgt)} (share of explained impact)", [_lbl(d["feature"]) for d in drivers],
                 [d["importance_pct"] for d in drivers], "Impact %")
    return {"table": table.name, "target": tgt, "task": "classification" if is_class else "regression",
            "positive_class": pos_class, "rows_used": len(df), "drivers": drivers, "findings": findings,
            "model": {"name": best["model"], "metric": metric, "score": round(best["score"], 3), "quality": quality,
                      "validated": "3-fold cross-validation; importance from permutation on a 25% hold-out",
                      "leaderboard": [{**b, "score": None if b["score"] is None else round(b["score"], 3)} for b in board]},
            "charts": [chart]}


# ------------------------------------------------------------------ segmentation
RFM_NAMES = ["Champions", "Loyal", "Promising", "Needs attention", "At risk", "Hibernating"]


def _pick_entity(table, df) -> str | None:
    dims = (table.profile or {}).get("dimensions", [])
    cands = [c for c in dims if 15 <= df[c].nunique() <= max(5000, len(df) // 3)]
    hinted = [c for c in cands if ENTITY_HINT.search(c)]
    pool = hinted or cands
    return max(pool, key=lambda c: df[c].nunique()) if pool else None


def segments(table, entity: str | None = None, measure: str | None = None, date_col: str | None = None) -> dict:
    """Group customers / accounts / products into behaviour segments."""
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_score
    from sklearn.preprocessing import StandardScaler

    df, prof = table.df, table.profile or {}
    ent = resolve_column(table, entity, ("dimension", "id", "text")) if entity else _pick_entity(table, df)
    if not ent:
        return {"error": "No entity column (like customer, account or product) with enough distinct values to segment."}
    meas = resolve_column(table, measure, ("measure",)) or prof.get("primary_measure")
    date = _date_col(table, date_col)
    d = df.dropna(subset=[ent])
    g = d.groupby(ent)
    feats = pd.DataFrame(index=g.size().index)
    mode = "behaviour"
    if date and meas:
        mode = "RFM"
        ref = d[date].max()
        feats["recency_days"] = (ref - g[date].max()).dt.days
        feats["frequency"] = g.size()
        feats["monetary"] = g[meas].sum()
    else:
        feats["records"] = g.size()
        for c in prof.get("measures", [])[:5]:
            feats[f"total {c}"] = g[c].sum()
    feats = feats.replace([np.inf, -np.inf], np.nan).dropna()
    if len(feats) < 12:
        return {"error": f"Only {len(feats)} {_lbl(ent)} values — too few to segment."}
    Z = feats.copy()
    for c in Z:
        if (Z[c] >= 0).all() and Z[c].skew() > 1:
            Z[c] = np.log1p(Z[c])
    Z = StandardScaler().fit_transform(Z)
    best = None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for k in range(2, min(6, len(feats) // 4) + 1):
            km = KMeans(k, n_init=10, random_state=RNG).fit(Z)
            idx = np.random.default_rng(RNG).choice(len(Z), min(len(Z), 3000), replace=False)
            s = silhouette_score(Z[idx], km.labels_[idx])
            if best is None or s > best[0] + 0.02:
                best = (s, k, km)
    sil, k, km = best
    feats["segment"] = km.labels_
    agg = feats.groupby("segment").agg(["mean"]).droplevel(1, axis=1)
    agg["count"] = feats.groupby("segment").size()
    value_col = "monetary" if mode == "RFM" else (feats.columns[1] if len(feats.columns) > 2 else "records")
    agg["value"] = feats.groupby("segment")[value_col].sum()
    agg = agg.sort_values("value", ascending=False)
    names = {}
    if mode == "RFM":
        score = (agg["frequency"].rank() + agg["monetary"].rank() - agg["recency_days"].rank())
        order = list(score.sort_values(ascending=False).index)
        pool = RFM_NAMES if len(order) > 3 else ["Champions", "Steady", "At risk"]
        for i, sgi in enumerate(order):
            names[sgi] = pool[i] if i < len(pool) - 1 else pool[-1]
        names[order[-1]] = "Hibernating" if k > 3 else ("At risk" if k > 2 else "Low value")
    else:
        for i, sgi in enumerate(agg.index):
            names[sgi] = ["High value", "Core", "Developing", "Long tail", "Small", "Dormant"][min(i, 5)]
    total_v, total_n = agg["value"].sum(), agg["count"].sum()
    segs = []
    for sgi, r in agg.iterrows():
        s = {"segment": names[sgi], "entities": int(r["count"]), "share_of_entities": round(r["count"] / total_n * 100, 1),
             "share_of_value": round(r["value"] / total_v * 100, 1) if total_v else None,
             "profile": {c: round(float(r[c]), 2) for c in feats.columns if c != "segment"}}
        s["examples"] = [str(x) for x in feats[feats["segment"] == sgi].sort_values(value_col, ascending=False).index[:3]]
        segs.append(s)
    vals = feats[value_col].sort_values(ascending=False)
    top20 = vals.head(max(1, len(vals) // 5)).sum() / vals.sum() if vals.sum() else None
    noun = entity_noun(ent)
    findings = [f"{len(feats):,} {noun} fall into {k} distinct segments ({mode} features, K-Means, "
                f"silhouette {sil:.2f} — {'clear' if sil > 0.4 else 'moderate' if sil > 0.25 else 'overlapping'} separation)."]
    for s in segs[:4]:
        findings.append(f"{s['segment']}: {s['entities']:,} {noun} ({s['share_of_entities']:.0f}%) bring "
                        f"{s['share_of_value']:.0f}% of {_lbl(meas or 'value')}"
                        + (f"; last active {s['profile']['recency_days']:.0f} days ago on average" if mode == "RFM" else "") + ".")
    if top20 is not None:
        findings.append(f"Concentration: the top 20% of {noun} account for {top20:.0%} of {_lbl(meas or 'records')}.")
    chart = _bar(f"Share of {_lbl(meas or 'value')} by segment", [s["segment"] for s in segs],
                 [s["share_of_value"] for s in segs], "% of value")
    single = re.sub(r"ies$", "y", noun) if noun.endswith("ies") else noun[:-1] if noun.endswith("s") else noun
    return {"table": table.name, "entity": ent, "entity_noun": noun, "entity_label": single, "measure": meas, "features": mode, "segments": segs,
            "top20_share": None if top20 is None else round(float(top20) * 100, 1), "findings": findings,
            "model": {"name": "K-Means clustering", "metric": "silhouette", "score": round(float(sil), 3), "k": k,
                      "detail": "number of segments chosen automatically by silhouette score; skewed features log-scaled"},
            "charts": [chart]}


# ------------------------------------------------------------------ anomalies
def anomalies(table, measure: str | None = None, date_col: str | None = None, grain: str | None = None) -> dict:
    from sklearn.ensemble import IsolationForest

    df, prof = table.df, table.profile or {}
    meas = resolve_column(table, measure, ("measure",)) or prof.get("primary_measure")
    date = _date_col(table, date_col)
    out = {"table": table.name, "measure": meas, "findings": [], "charts": []}
    if date and df[date].notna().sum() > 20:
        gr = grain if grain in GRAIN_RULE else _grain(df[date].dropna())
        s = time_series(df, date, meas, "sum" if meas else "count", gr).astype(float)
        s = s.iloc[1:-1] if len(s) > 8 else s   # first and last buckets are often partial
        win = {"D": 15, "W": 9, "M": 7, "Q": 5, "Y": 3}[gr]
        base = s.rolling(win, center=True, min_periods=3).median()
        resid = s - base
        mad = (resid - resid.median()).abs().median() * 1.4826
        z = resid / (mad if mad and mad > 0 else resid.std() or 1)
        hits = z[z.abs() > 3.5].sort_values(key=np.abs, ascending=False).head(6)
        out["time_anomalies"] = [{"period": period_label(i, gr), "value": float(s[i]), "expected": float(base[i]),
                                  "deviation_pct": round(float((s[i] - base[i]) / base[i] * 100), 1) if base[i] else None,
                                  "z": round(float(z[i]), 1)} for i in hits.index]
        for a in out["time_anomalies"][:4]:
            dirn = "above" if a["value"] > a["expected"] else "below"
            out["findings"].append(f"{a['period']}: {_lbl(meas or 'records')} {fmt(a['value'])} was "
                                   f"{abs(a['deviation_pct'] or 0):.0f}% {dirn} the expected {fmt(a['expected'])}.")
        if not hits.size:
            out["findings"].append(f"No unusual periods: {_lbl(meas or 'records')} stayed within its normal range.")
        labels = [period_label(i, gr) for i in s.index]
        pts = [float(s[i]) if i in hits.index else None for i in s.index]
        out["charts"].append({"type": "line", "title": f"{_lbl(meas or 'Records')} with unusual periods", "labels": labels,
                              "series": [{"name": "Actual", "data": [float(v) for v in s.values]},
                                         {"name": "Expected", "data": [None if pd.isna(v) else float(v) for v in base.values], "style": "dashed"},
                                         {"name": "Unusual", "data": pts, "style": "points"}], "format": "number"})
    nums = [c for c in prof.get("measures", []) if df[c].notna().mean() > 0.8][:6]
    if nums and len(df) >= 50:
        d = _sample(df.dropna(subset=nums), 20_000)
        X = d[nums].astype(float)
        Xs = (X - X.median()) / (X.quantile(0.75) - X.quantile(0.25)).replace(0, 1)
        iso = IsolationForest(n_estimators=200, contamination="auto", random_state=RNG).fit(Xs)
        sc = -iso.score_samples(Xs)
        thr = np.quantile(sc, 0.99)
        top = d.assign(_s=sc)[sc >= thr].sort_values("_s", ascending=False).head(5)
        label_col = next((c for c in prof.get("columns", {}) if prof["columns"][c]["role"] == "id"), None)
        recs = []
        for i, r in top.iterrows():
            why = Xs.loc[i].abs().idxmax()
            recs.append({"record": str(r[label_col]) if label_col else str(i), "unusual_in": why, "value": float(r[why]),
                         "typical": float(X[why].median())})
        out["record_anomalies"] = recs
        out["unusual_record_share"] = round(float((sc >= thr).mean() * 100), 2)
        if recs:
            out["findings"].append(f"Isolation Forest flags about 1% of records as unusual; the strongest are mainly unusual in "
                                   + ", ".join(sorted({_lbl(r['unusual_in']) for r in recs})) + ".")
    out["model"] = {"name": "Robust residual z-score + Isolation Forest",
                    "detail": "periods: deviation from a rolling median beyond 3.5 robust standard deviations; "
                              "records: Isolation Forest (200 trees), top 1% most isolated"}
    if not out["findings"]:
        out["findings"].append("Nothing unusual detected.")
    return out


# ------------------------------------------------------------------ forecast
def forecast_metric(table, measure: str | None = None, date_col: str | None = None, periods: int = 6,
                    grain: str | None = None, count: bool = False) -> dict:
    from .forecasting import clean_grain_series, forecast

    df, prof = table.df, table.profile or {}
    meas = None if count else (resolve_column(table, measure, ("measure",)) or prof.get("primary_measure"))
    date = _date_col(table, date_col)
    if not date:
        return {"error": "No date column to forecast over."}
    d = df.dropna(subset=[date])
    gr = grain if grain in GRAIN_RULE else _grain(d[date])
    agg = "sum" if meas else "count"
    s = time_series(d, date, meas, agg, gr).astype(float).fillna(0.0)
    from .common import last_period_partial
    if last_period_partial(d, date, gr, s):
        s = s.iloc[:-1]
    if len(s) < 8:
        return {"error": f"Only {len(s)} periods of history — need at least 8 to forecast."}
    s_clean = clean_grain_series(d, date, meas, agg, gr, s).series
    periods = int(max(1, min(periods, 24)))
    fr = forecast(s_clean.values, periods, gr, nonneg=bool((s >= 0).all()), max_backtests=6)
    step = pd.tseries.frequencies.to_offset(GRAIN_RULE[gr])
    future = [s.index[-1] + step * (i + 1) for i in range(periods)]
    last_n = s.values[-periods:]
    total_f = float(np.sum(fr.values))
    prev = float(np.sum(last_n)) if len(last_n) == periods else None
    chg = (total_f - prev) / prev * 100 if prev else None
    gname = {"D": "days", "W": "weeks", "M": "months", "Q": "quarters", "Y": "years"}[gr]
    findings = [f"Next {periods} {gname}: {_lbl(meas or 'records')} forecast at {fmt(total_f)} in total"
                + (f" ({chg:+.1f}% vs the previous {periods} {gname})" if chg is not None else "") + ".",
                f"80% range for the period: {fmt(float(np.sum(fr.low)))} to {fmt(float(np.sum(fr.high)))}.",
                f"Model: {fr.method}, chosen from a backtest tournament"
                + (f" with {fr.wape * 100:.1f}% average error ({fr.accuracy_label} accuracy)." if fr.wape is not None else ".")]
    hist = s.iloc[-min(len(s), 36):]
    labels = [period_label(i, gr) for i in list(hist.index) + future]
    n_h = len(hist)
    chart = {"type": "line", "title": f"{_lbl(meas or 'Records')} forecast", "labels": labels, "format": "number",
             "series": [{"name": "Actual", "data": [float(v) for v in hist.values] + [None] * periods},
                        {"name": "Forecast", "data": [None] * (n_h - 1) + [float(hist.values[-1])] + [float(v) for v in fr.values], "style": "dashed"},
                        {"name": "80% range (high)", "data": [None] * n_h + [float(v) for v in fr.high], "style": "band_upper"},
                        {"name": "80% range (low)", "data": [None] * n_h + [float(v) for v in fr.low], "style": "band_lower"}]}
    return {"table": table.name, "measure": meas, "grain": gr, "periods": periods,
            "forecast": [{"period": period_label(p, gr), "value": round(float(v), 2), "low": round(float(lo), 2),
                          "high": round(float(hi), 2)} for p, v, lo, hi in zip(future, fr.values, fr.low, fr.high)],
            "total": round(total_f, 2), "change_vs_previous_pct": None if chg is None else round(chg, 1), "findings": findings,
            "model": {"name": fr.method, "metric": "WAPE (backtest)", "score": None if fr.wape is None else round(fr.wape, 4),
                      "quality": fr.accuracy_label, "backtests": fr.backtests,
                      "leaderboard": (fr.leaderboard or [])[:5]},
            "charts": [chart]}


# ------------------------------------------------------------------ automatic brief (works without Claude)
def auto_findings(table) -> dict:
    """Runs the whole toolkit on one table with sensible defaults. Used by the agent and its no-AI fallback."""
    out = {"health": data_health(table)}
    prof = table.profile or {}
    target = prof.get("primary_measure")
    # a profit-like measure is usually the better driver target
    for m in prof.get("measures", []):
        if re.search(r"profit|margin|revenue|amount|sales|arr|mrr", m, re.I):
            target = m if re.search(r"profit|margin", m, re.I) else target or m
    jobs = {"forecast": lambda: forecast_metric(table, prof.get("primary_measure")),
            "drivers": lambda: key_drivers(table, target),
            "segments": lambda: segments(table),
            "anomalies": lambda: anomalies(table, prof.get("primary_measure"))}
    for k, fn in jobs.items():
        try:
            out[k] = fn()
        except Exception as e:  # noqa: BLE001
            out[k] = {"error": f"{type(e).__name__}: {e}"[:200]}
    return out
