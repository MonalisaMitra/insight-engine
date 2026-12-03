"""Schema-aware entity extraction.

Finds tables, dashboards (groups), columns, category values, numbers, time ranges, aggregation words and
time grains in a question, then produces a *delexicalised* version of the question, e.g.

    "top 5 customers by profit in the west last year"
 -> "top NUM DIM by MEASURE in the VALUE PERIOD"

The intent model is trained on these masked sentences, so it works on any schema it has never seen.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz, process
from rapidfuzz.distance import OSA

from .lexicon import AGG_WORDS, BOTTOM_WORDS, GRAIN_WORDS, MONTHS, STOPWORDS, SYNONYMS, TOP_WORDS

HARD_STOP = {"the", "a", "an", "of", "for", "in", "on", "by", "and", "or", "to", "is", "are", "me", "show", "what",
             "which", "how", "with", "from", "at", "it", "this", "that", "do", "does", "vs", "versus", "per", "each",
             "give", "tell", "please", "all", "any", "my", "our", "i", "you", "can", "be", "was", "has", "have",
             "between", "over", "about", "than", "much", "many", "most", "least", "top", "bottom", "who", "where"}

MONTH_RE = "|".join(sorted(MONTHS.keys(), key=len, reverse=True))
UNIT_RE = r"(day|week|month|quarter|year)s?"


def typo_score(a: str, b: str, **_) -> float:
    """Edit similarity that forgives swapped letters (regoin -> region)."""
    if abs(len(a) - len(b)) > 3:
        return fuzz.ratio(a, b)
    return max(fuzz.ratio(a, b), 100 - 12 * OSA.distance(a, b))


GENERIC_TIME = {"date", "day", "days", "week", "weeks", "month", "months", "quarter", "quarters", "year", "years", "time", "period"}


def norm(s: str) -> str:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(s))
    s = s.lower().replace("_", " ").replace("-", " ").replace("/", " ")
    s = re.sub(r"[^a-z0-9&%.' ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def singular(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


@dataclass
class Extraction:
    question: str
    masked: str = ""
    table: str | None = None
    table_explicit: bool = False
    group: str | None = None
    measures: list[str] = field(default_factory=list)
    dimensions: list[str] = field(default_factory=list)
    date_cols: list[str] = field(default_factory=list)
    filters: dict[str, list] = field(default_factory=dict)
    numbers: list[float] = field(default_factory=list)
    top_n: int | None = None
    horizon: tuple[int, str] | None = None
    years: list[int] = field(default_factory=list)
    time_range: dict | None = None
    agg: str | None = None
    grain: str | None = None
    direction: str | None = None
    tokens: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- pre-pass: time, numbers
def _prepass(q: str, ex: Extraction) -> str:
    s = " " + q.lower() + " "
    s = re.sub(r"[?!,;:()\"]", " ", s)

    def sub(pattern, repl_fn):
        nonlocal s
        s = re.sub(pattern, repl_fn, s)

    # forecast horizon: next 6 months / coming 3 quarters
    def _hz(m):
        ex.horizon = (int(m.group(2)), m.group(3)[0].upper())
        return f" {m.group(1)} NUM {m.group(3)}s "
    sub(rf"\b(next|coming|upcoming|following|future)\s+(\d+)\s+{UNIT_RE}\b", _hz)

    def _hz1(m):
        ex.horizon = (1, m.group(2)[0].upper())
        return f" {m.group(1)} {m.group(2)} "
    if not ex.horizon:
        sub(r"\b(next|coming|upcoming)\s+(month|quarter|year|week)\b", _hz1)

    def _last_n(m):
        ex.time_range = {"type": "last", "n": int(m.group(2)), "unit": m.group(3)[0].upper(), "label": m.group(0).strip()}
        return " PERIOD "
    sub(rf"\b(last|past|previous|recent|trailing)\s+(\d+)\s+{UNIT_RE}\b", _last_n)

    def _rel(m):
        kind = {"this": "this", "current": "this", "last": "prev", "previous": "prev", "prior": "prev"}[m.group(1)]
        if ex.time_range and ex.time_range.get("type") == "this" and kind == "prev":
            ex.time_range["vs_prev"] = True
            return " PERIOD "
        if kind == "this" and ex.time_range and ex.time_range.get("type") == "prev":
            ex.time_range = {"type": "this", "unit": m.group(2)[0].upper(), "label": m.group(0).strip(), "vs_prev": True}
            return " PERIOD "
        ex.time_range = {"type": kind, "unit": m.group(2)[0].upper(), "label": m.group(0).strip()}
        return " PERIOD "
    sub(r"\b(this|current|last|previous|prior)\s+(year|month|quarter|week)\b", _rel)

    def _ytd(m):
        ex.time_range = {"type": "ytd", "unit": "Y", "label": "year to date"}
        return " PERIOD "
    sub(r"\b(ytd|year to date)\b", _ytd)

    def _between(m):
        y1, y2 = sorted([int(m.group(2)), int(m.group(3))])
        ex.time_range = {"type": "years", "start": y1, "end": y2, "label": f"{y1}–{y2}"}
        return " PERIOD "
    sub(r"\b(between|from)\s+((?:19|20)\d{2})\s+(?:and|to|-)\s+((?:19|20)\d{2})\b", _between)

    def _monthyear(m):
        mo = MONTHS[m.group(1)]
        ex.time_range = {"type": "month", "year": int(m.group(2)), "month": mo, "label": f"{m.group(1).title()} {m.group(2)}"}
        return " PERIOD "
    sub(rf"\b({MONTH_RE})\s+((?:19|20)\d{{2}})\b", _monthyear)

    def _q(m):
        ex.time_range = {"type": "quarter", "q": int(m.group(1)), "year": int(m.group(2)), "label": f"Q{m.group(1)} {m.group(2)}"}
        return " PERIOD "
    sub(r"\bq([1-4])\s*((?:19|20)\d{2})\b", _q)

    def _year(m):
        ex.years.append(int(m.group(1)))
        return " YEAR "
    sub(r"\b((?:19|20)\d{2})\b", _year)

    def _topn(m):
        ex.top_n = int(m.group(2))
        return f" {m.group(1)} NUM "
    sub(r"\b(top|bottom|best|worst|highest|lowest|first|largest|smallest|leading)\s+(\d+)\b", _topn)

    def _num(m):
        try:
            ex.numbers.append(float(m.group(0).replace(",", "")))
        except ValueError:
            pass
        return " NUM "
    sub(r"(?<![A-Za-z])\d[\d,]*\.?\d*%?(?![A-Za-z])", _num)
    return s


# ---------------------------------------------------------------- alias indexes
GENERIC = {"name", "id", "key", "code", "amt", "value", "val", "no", "num", "nbr", "txt", "type", "flag"}


def plural(w: str) -> str:
    if w.endswith("y") and len(w) > 3 and w[-2] not in "aeiou":
        return w[:-1] + "ies"
    if w.endswith("s"):
        return w
    if w.endswith(("x", "ch", "sh")):
        return w + "es"
    return w + "s"


def column_aliases(col: str) -> dict[str, int]:
    """alias -> score (100 exact name, ~95 variants, ~88 synonyms, 85 last word)."""
    out: dict[str, int] = {}

    def add(a: str, sc: int):
        if a and a not in HARD_STOP and len(a) > 1:
            out[a] = max(out.get(a, 0), sc)

    n = norm(col)
    words = n.split()
    add(n, 100)
    add(" ".join(singular(w) for w in words), 98)
    add(" ".join(words[:-1] + [plural(words[-1])]), 98)
    core = [w for w in words if w not in GENERIC]
    if core and core != words:
        add(" ".join(core), 93)
        add(" ".join(words[:-1][:-1] + [plural(core[-1])]) if len(core) == 1 else " ".join(core[:-1] + [plural(core[-1])]), 92)
    if len(words) > 1 and words[-1] not in GENERIC:
        add(words[-1], 84)   # "net sales" -> sales, "unit price" -> price
        add(plural(words[-1]), 83)
    if n == "amt":
        add("amount", 95)
    for key, syns in SYNONYMS.items():
        if any(sy.replace("_", " ") == n or sy.replace("_", " ") in core for sy in syns):
            add(key, 88)
            add(plural(key) if not key.endswith("s") else key, 87)
    return out


class TableIndex:
    """Pre-computed alias & value lookups for one table (cached per catalog table)."""

    def __init__(self, table):
        self.table = table
        prof = table.profile
        self.aliases: dict[str, list[tuple[str, int]]] = {}
        for col, info in prof["columns"].items():
            for a, sc in column_aliases(col).items():
                self.aliases.setdefault(a, []).append((col, sc))
        for term, col in (getattr(table, "synonyms", None) or {}).items():   # business glossary from connection rules
            self.aliases.setdefault(norm(term), []).append((col, 99))
        for a in self.aliases:
            self.aliases[a].sort(key=lambda t: -t[1])
        self.values: dict[str, tuple[str, object]] = {}
        df = table.df
        for col in prof["dimensions"] + [c for c, i in prof["columns"].items() if i["role"] == "id" and i["nunique"] <= 5000]:
            info = prof["columns"][col]
            if info["nunique"] > 5000:
                continue
            for v in df[col].dropna().unique()[:5000]:
                key = norm(v)
                if len(key) < 2 or key in HARD_STOP or key.isdigit():
                    continue
                # do not let a value shadow a more frequent column word
                self.values.setdefault(key, (col, v))
        self.alias_keys = list(self.aliases.keys())
        self.value_keys = list(self.values.keys())


_index_cache: dict[int, TableIndex] = {}


def get_index(table) -> TableIndex:
    idx = table.__dict__.get("_ie_index")   # cached on the table object itself; a reloaded table gets a fresh index
    if idx is None:
        idx = TableIndex(table)
        table.__dict__["_ie_index"] = idx
    return idx


def _ngrams(tokens, consumed, max_n=4):
    for n in range(max_n, 0, -1):
        for i in range(len(tokens) - n + 1):
            if any(consumed[i:i + n]):
                continue
            if n > 1 and (tokens[i] in HARD_STOP or tokens[i + n - 1] in HARD_STOP):
                continue  # "by category" must not fuzzy-match "sub category"
            yield i, i + n, " ".join(tokens[i:i + n])


def _match_columns(tokens, consumed, idx: TableIndex):
    """Returns list of (start, end, col, score)."""
    hits = []
    consumed = list(consumed)
    for i, j, phrase in _ngrams(tokens, consumed, 4):
        if phrase.isupper() or any(t.isupper() for t in tokens[i:j]):
            continue  # placeholders
        if all(t in HARD_STOP for t in phrase.split()):
            continue
        cands = idx.aliases.get(phrase) or idx.aliases.get(" ".join(singular(w) for w in phrase.split()))
        score = cands[0][1] if cands else 0
        if not cands and len(phrase) >= 4 and phrase not in STOPWORDS:
            m = process.extractOne(phrase, idx.alias_keys, scorer=typo_score, score_cutoff=86)
            if m:
                cands = idx.aliases[m[0]]
                score = int(m[1] * cands[0][1] / 100)
        if cands:
            hits.append((i, j, cands[0][0], score))
            for k in range(i, j):
                consumed[k] = True
    return hits


def _match_values(tokens, consumed, idx: TableIndex, multi_only: bool = False):
    hits = []
    consumed = list(consumed)
    for i, j, phrase in _ngrams(tokens, consumed, 4):
        if multi_only and (j - i < 2 or phrase not in idx.values):
            continue
        if any(t.isupper() for t in tokens[i:j]) or phrase in STOPWORDS:
            continue
        hit = idx.values.get(phrase)
        if not hit and len(phrase) >= 5:
            m = process.extractOne(phrase, idx.value_keys, scorer=typo_score, score_cutoff=90)
            if m:
                hit = idx.values[m[0]]
        if hit:
            hits.append((i, j, hit[0], hit[1]))
            for k in range(i, j):
                consumed[k] = True
    return hits


def _match_named(tokens, names: list[str], cutoff=88):
    """Match table / group names. Returns (name, start, end, score) or None."""
    best = None
    lookup: dict[str, str] = {}
    for name in names:
        full = norm(name)
        lookup[full] = name
        for part in re.split(r"\s*/\s*|\s*-\s*|\(|\)|\.", str(name)):
            p = norm(part)
            if p and p not in HARD_STOP and len(p) >= 3:
                lookup.setdefault(p, name)
                lookup.setdefault(" ".join(singular(w) for w in p.split()), name)
    keys = list(lookup.keys())
    consumed = [False] * len(tokens)
    for i, j, phrase in _ngrams(tokens, consumed, 5):
        if any(t.isupper() for t in tokens[i:j]) or phrase in HARD_STOP or len(phrase) < 3:
            continue
        sc = 100 if phrase in lookup else 0
        key = phrase
        if not sc and len(phrase) >= 5:
            m = process.extractOne(phrase, keys, scorer=fuzz.ratio, score_cutoff=cutoff)
            if m:
                key, sc = m[0], m[1]
        if sc and (best is None or (j - i, sc) > (best[2] - best[1], best[3])):
            best = (lookup[key], i, j, sc)
    return best


# ---------------------------------------------------------------- main entry
def extract(question: str, catalog, context_table: str | None = None) -> Extraction:
    ex = Extraction(question=question)
    pre = _prepass(question, ex)
    tokens = [t.strip(".'") for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9&'.%-]*", pre)]
    tokens = [t if t in {"NUM", "PERIOD", "YEAR"} else norm(t) for t in tokens]
    tokens = [t for t in tokens if t]
    ex.tokens = tokens
    low = " " + " ".join(tokens) + " "

    # aggregation, grain, direction (words stay in masked text: the model uses them too)
    for agg, words in AGG_WORDS.items():
        if any(f" {w} " in low for w in words):
            ex.agg = ex.agg or agg
    for g, words in GRAIN_WORDS.items():
        if any(f" {w} " in low for w in words):
            ex.grain = g
            break
    if any(f" {w} " in low for w in BOTTOM_WORDS):
        ex.direction = "bottom"
    elif any(f" {w} " in low for w in TOP_WORDS):
        ex.direction = "top"

    # ---- which table / dashboard?
    tables = list(catalog.tables.values())
    consumed = [t in {"NUM", "PERIOD", "YEAR"} for t in tokens]
    tag = list(tokens)
    span_id: list = [None] * len(tokens)

    group_hit = None
    table_hint = None
    groups = catalog.groups()
    if len(groups) and any(w in low for w in (" dashboard", " workbook", " report", " database", " file", " source")):
        group_hit = _match_named(tokens, list(groups.keys()), cutoff=85)
    table_hit = _match_named(tokens, [t.name for t in tables], cutoff=88)

    # two or more database names in one question -> compare them in the combined cross-database table
    force_tables = None
    for t in tables:
        if "source_database" in t.df.columns:
            idx_c = get_index(t)
            hits = {v for _, _, col, v in _match_values(tokens, [False] * len(tokens), idx_c) if col == "source_database"}
            if len(hits) >= 2:
                force_tables, group_hit, table_hit = [t], None, None
                break

    if group_hit and (not table_hit or (group_hit[2] - group_hit[1]) >= (table_hit[2] - table_hit[1])):
        ex.group = group_hit[0]
        for k in range(group_hit[1], group_hit[2]):
            consumed[k] = True
            tag[k] = "TABLE"
            span_id[k] = ("g", group_hit[1])
        table_hit = None
    elif table_hit:
        tname, i, j, _ = table_hit
        # if the phrase is also an exact column alias of that table (e.g. table "sales" & column "sales"),
        # keep it as a column — but remember the table.
        idx = get_index(catalog.get(tname))
        phrase = " ".join(tokens[i:j])
        near_table_word = any(w in tokens[max(0, i - 2):j + 2] for w in ("table", "dataset", "view", "sheet", "data"))
        col_score = max((sc for _, sc in idx.aliases.get(phrase, [])), default=0)
        ctx_t = catalog.get(context_table) if context_table else None
        if ctx_t is not None and ctx_t.name != tname:
            # the word is an exact column of the table the user is working in -> keep it a column there
            if max((sc for _, sc in get_index(ctx_t).aliases.get(phrase, [])), default=0) >= 97 and not near_table_word:
                tname = None
        if tname is None:
            pass
        elif col_score >= 97 and not near_table_word and len(catalog.get(tname).df.columns) > 1:
            table_hint = tname
        else:
            ex.table, ex.table_explicit = tname, True
            for k in range(i, j):
                consumed[k] = True
                tag[k] = "TABLE"
                span_id[k] = ("t", i)

    # ---- score candidate tables by how well the question matches their columns/values
    candidates = force_tables or [catalog.get(ex.table)] if (force_tables or ex.table) else (
        [catalog.get(n) for n in groups.get(ex.group, [])] if ex.group else tables)
    best = None
    for t in candidates:
        if t is None:
            continue
        idx = get_index(t)
        c0 = list(consumed)
        vh_multi = _match_values(tokens, c0, idx, multi_only=True)   # exact multi-word values first ("sales india")
        for i, j, *_ in vh_multi:
            for k in range(i, j):
                c0[k] = True
        ch = _match_columns(tokens, c0, idx)
        c2 = list(c0)
        for i, j, *_ in ch:
            for k in range(i, j):
                c2[k] = True
        vh = vh_multi + _match_values(tokens, c2, idx)
        score = sum((10 if " ".join(tokens[h[0]:h[1]]) in GENERIC_TIME else h[3] * (h[1] - h[0])) for h in ch) + 60 * len(vh) + (25 if t.name == context_table else 0) + (30 if t.name == table_hint else 0) + min(len(t.df), 10**6) / 10**8
        if best is None or score > best[0]:
            best = (score, t, ch, vh)

    if best:
        _, t, col_hits, val_hits = best
        if not ex.group or col_hits or val_hits:
            ex.table = t.name
        prof = t.profile
        for i, j, col, _ in col_hits:
            role = prof["columns"][col]["role"]
            if role == "measure":
                ex.measures.append(col) if col not in ex.measures else None
                label = "MEASURE"
            elif role == "date":
                ex.date_cols.append(col) if col not in ex.date_cols else None
                label = "DATE"
            elif role in ("dimension", "id", "text"):
                ex.dimensions.append(col) if col not in ex.dimensions else None
                label = "DIM"
            else:
                label = "DIM"
            for k in range(i, j):
                tag[k] = label
                consumed[k] = True
                span_id[k] = ("c", i)
        for i, j, col, val in val_hits:
            ex.filters.setdefault(col, [])
            if val not in ex.filters[col]:
                ex.filters[col].append(val)
            for k in range(i, j):
                tag[k] = "VALUE"
                consumed[k] = True
                span_id[k] = ("v", i)

    # collapse multi-token spans into one placeholder ("customer name" -> DIM, not DIM DIM)
    masked = []
    for k, tok in enumerate(tag):
        if k and span_id[k] is not None and span_id[k] == span_id[k - 1]:
            continue
        masked.append(tok)
    ex.masked = " ".join(masked)
    return ex
