"""Question engine: turns an English question into a query plan. No LLM.

Steps:
  1. intent    - keyword rules (why / trend / top / anomaly / forecast / compare / total / overview)
  2. metric    - fuzzy match against metric synonyms in the semantic layer
  3. group by  - fuzzy match against dimension synonyms ("by region", "which product")
  4. filters   - match words to actual values in the data ("East", "Cold Brew")
  5. time      - rule-based time phrases (see timeparse.py)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from rapidfuzz import fuzz, process

from .config import UNPARSED_LOG
from .semantic import Dataset
from .store import Store
from .timeparse import Period, parse_period

INTENT_RULES: list[tuple[str, str]] = [
    ("why", r"\bwhy\b|\breason\b|\bcause[sd]?\b|\bdriv(?:er|ers|ing|en)\b|\bexplain\b|\bwhat happened\b|\bbehind\b|\bdue to\b"),
    ("forecast", r"\bforecast\b|\bpredict\w*\b|\bproject(?:ion|ed)?\b|\bnext (?:month|quarter|year|\d+)\b|\bwill\b|\bexpect\w*\b|\bfuture\b|\boutlook\b"),
    ("anomaly", r"\banomal\w*\b|\bunusual\b|\bspike\w*\b|\boutlier\w*\b|\bstrange\b|\bodd\b|\bweird\b|\bsurpris\w*\b|\bjump\w*\b"),
    ("target", r"\btarget\w*\b|\bgoal\w*\b|\bquota\b|\bplan\b|\bbudget\b|\bon track\b"),
    ("trend", r"\btrend\w*\b|\b(?:by|per) (?:month|week|day)\b|\bmonth ?wise\b|\bover time\b|\bgrow(?:th|ing)?\b|\bmonthly\b|\bweekly\b|\bdaily\b|\bmonth by month\b|\btrajectory\b|\bdeclin\w*\b|\bgoing\b"),
    ("top_n", r"\btop\b|\bbest\b|\bhighest\b|\bbiggest\b|\blargest\b|\bmost\b|\bleading\b|\bbottom\b|\bworst\b|\blowest\b|\bsmallest\b|\bleast\b|\brank\w*\b|\bwhich\b"),
    ("compare", r"\bcompare\w*\b|\bcomparison\b|\bvs\.?\b|\bversus\b|\bagainst\b|\bdifference\b"),
    ("total", r"\bhow much\b|\bhow many\b|\btotal\b|\bwhat (?:is|was|are|were)\b|\bshow\b|\bgive\b|\bsum\b|\bcount\b|\baverage\b"),
    ("overview", r"\boverview\b|\bsummary\b|\bsummar\w*\b|\binsights?\b|\bhow are we doing\b|\bhow is\b|\bhow did\b|\bhighlights?\b|\bupdate\b|\bstatus\b|\bperformance\b"),
]

STOP = {"the", "a", "an", "of", "in", "on", "for", "to", "by", "and", "or", "is", "was", "were", "are",
        "what", "which", "who", "how", "why", "did", "do", "does", "me", "show", "our", "we", "my", "with",
        "last", "this", "than", "vs", "per", "each", "from", "at", "it", "be", "has", "have", "top", "most"}


@dataclass
class Plan:
    question: str
    dataset: str
    intent: str
    metric: str
    group_by: str | None
    filters: dict[str, list[str]]
    period: Period | None
    top_n: int = 5
    ascending: bool = False
    confidence: float = 1.0
    notes: list[str] = field(default_factory=list)

    def understood(self) -> dict:
        return {
            "dataset": self.dataset, "intent": self.intent, "metric": self.metric,
            "group_by": self.group_by, "filters": self.filters,
            "period": self.period.as_dict() if self.period else None,
            "top_n": self.top_n if self.intent == "top_n" else None,
            "confidence": round(self.confidence, 2), "notes": self.notes,
        }


def _ngrams(words: list[str], n_max: int = 3) -> list[str]:
    return [" ".join(words[i:i + n]) for n in range(1, n_max + 1) for i in range(len(words) - n + 1)]


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9\-&']*", text.lower())


def detect_intent(q: str) -> tuple[str, bool]:
    """Return (intent, matched_any_rule)."""
    t = q.lower()
    for intent, pattern in INTENT_RULES:
        if re.search(pattern, t):
            # "which region grew most" is a ranking, not a trend
            if intent == "trend" and re.search(INTENT_RULES[5][1], t) and re.search(r"\b(?:which|top|most|best|highest)\b", t):
                return "top_n", True
            return intent, True
    return "overview", False


def _match_synonyms(grams: list[str], options: dict[str, list[str]], cutoff: int = 88) -> tuple[str | None, float]:
    """Best option whose synonym matches one of the n-grams."""
    best, best_score = None, 0.0
    for key, syns in options.items():
        for s in syns:
            m = process.extractOne(s, grams, scorer=fuzz.ratio, score_cutoff=cutoff)
            if m:
                # prefer longer synonyms ("units sold" over "units")
                score = m[1] + min(len(s), 15) * 0.5
                if score > best_score:
                    best, best_score = key, score
    return best, best_score


class QuestionEngine:
    def __init__(self, store: Store) -> None:
        self.store = store

    def pick_dataset(self, q: str, name: str | None) -> Dataset:
        if name:
            if name not in self.store.datasets:
                raise KeyError(f"Unknown dataset '{name}'. Available: {list(self.store.datasets)}")
            return self.store.datasets[name]
        if not self.store.datasets:
            raise RuntimeError("No datasets loaded")
        grams = _ngrams(_words(q))
        scored = []
        for ds in self.store.datasets.values():
            syns = {k: m.synonyms for k, m in ds.metrics.items()} | {k: d.synonyms for k, d in ds.dimensions.items()}
            _, s = _match_synonyms(grams, syns)
            scored.append((s, ds.name == "sales", ds.name))
        return self.store.datasets[max(scored)[2]]

    def parse(self, question: str, dataset: str | None = None) -> Plan:
        q = question.strip()
        ds = self.pick_dataset(q, dataset)
        words = _words(q)
        grams = _ngrams(words)
        content_grams = _ngrams([w for w in words if w not in STOP])
        notes: list[str] = []
        confidence = 1.0

        intent, matched = detect_intent(q)
        if not matched:
            confidence -= 0.2

        # metric
        metric, mscore = _match_synonyms(grams, {k: m.synonyms for k, m in ds.metrics.items()})
        if not metric:
            metric = ds.default_metric
            confidence -= 0.15
            notes.append(f"No metric named, using {metric}")

        # filters: actual values found in the question ("east", "cold brew")
        filters: dict[str, list[str]] = {}
        for dim in ds.dimensions:
            values = self.store.distinct_values(ds, dim)
            lower = {v.lower(): v for v in values}
            for g in content_grams:
                if len(g) < 3:
                    continue
                hit = process.extractOne(g, list(lower), scorer=fuzz.ratio, score_cutoff=90)
                if hit and lower[hit[0]] not in filters.get(dim, []):
                    filters.setdefault(dim, []).append(lower[hit[0]])
        # remove filters that are really a sub-match of a longer one in another dimension
        filters = {d: v for d, v in filters.items() if v}

        # group by: "by region", "which product", "top customers"
        group_by, _ = _match_synonyms(grams, {k: d.synonyms for k, d in ds.dimensions.items()})
        if group_by and group_by in filters and intent not in ("top_n",):
            # "sales in East" -> filter, not a group by
            group_by = None if not re.search(rf"\bby\s+{group_by}\b|\beach\s+{group_by}\b", q.lower()) else group_by
        if intent == "top_n" and not group_by:
            group_by = next(iter(ds.dimensions), None)
            notes.append(f"Ranking by {group_by}")
        if intent == "compare" and not group_by:
            multi = [d for d, v in filters.items() if len(v) > 1]
            group_by = multi[0] if multi else None

        # time
        period = None
        rng = self.store.date_range(ds)
        if rng:
            period = parse_period(q, rng[1], rng[0])
            if not period.explicit:
                notes.append(f"No time period named, using {period.label}")

        # top N
        top_n = 5
        m = re.search(r"\b(?:top|bottom|best|worst)\s+(\d{1,2})\b", q.lower())
        if m:
            top_n = int(m.group(1))
        ascending = bool(re.search(r"\b(bottom|worst|lowest|smallest|least|weakest|poorest)\b", q.lower()))

        if confidence < 0.7:
            self._log_unparsed(q)

        return Plan(question=q, dataset=ds.name, intent=intent, metric=metric, group_by=group_by,
                    filters=filters, period=period, top_n=top_n, ascending=ascending,
                    confidence=max(confidence, 0.0), notes=notes)

    @staticmethod
    def _log_unparsed(q: str) -> None:
        """Questions the engine struggled with -> future synonyms / training data."""
        try:
            UNPARSED_LOG.parent.mkdir(parents=True, exist_ok=True)
            with UNPARSED_LOG.open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now().isoformat(timespec='seconds')}\t{q}\n")
        except OSError:
            pass

    def suggestions(self, ds_name: str | None = None) -> list[str]:
        ds = self.store.datasets.get(ds_name) if ds_name else next(iter(self.store.datasets.values()), None)
        if not ds:
            return []
        m = ds.metrics[ds.default_metric].synonyms[0]
        dims = list(ds.dimensions)
        d1 = dims[0] if dims else None
        d2 = dims[1] if len(dims) > 1 else d1
        out = [f"How did {m} do last quarter?", f"Why did {m} change last quarter?"]
        if d1:
            out.append(f"Top 5 {d1} by {m}")
        out += [f"{m.capitalize()} trend over the last 12 months", f"Any unusual spikes in {m}?",
                f"Forecast {m} for the next 3 months"]
        if d2 and d2 != d1:
            out.append(f"Compare {m} by {d2} this year vs last year")
        if ds.targets:
            out.append(f"Are we on track against target?")
        return out
