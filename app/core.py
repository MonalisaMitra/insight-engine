"""The app's brain: question engine + insight engine on top of the store."""
from __future__ import annotations

import io
import logging
from functools import lru_cache

import pandas as pd

from .formatting import fmt
from .insight_engine import InsightEngine
from .question_engine import QuestionEngine
from .store import Store
from .timeparse import parse_period

log = logging.getLogger(__name__)


class InsightApp:
    def __init__(self) -> None:
        self.store = Store()
        self.store.load_config()
        self.questions = QuestionEngine(self.store)
        self.insights = InsightEngine(self.store)

    # ------------------------------------------------------------ main API
    def ask(self, question: str, dataset: str | None = None) -> dict:
        if not question or not question.strip():
            return {"error": "Ask a question, e.g. 'Why did sales drop last quarter?'",
                    "suggestions": self.questions.suggestions(dataset)}
        plan = self.questions.parse(question, dataset)
        found = self.insights.run(plan)
        answer = " ".join(i.headline for i in found[:3]) or "I couldn't find anything notable for that question."
        result = {
            "question": question,
            "answer": answer,
            "insights": [i.to_dict() for i in found],
            "understood": plan.understood(),
        }
        if plan.confidence < 0.7:
            result["suggestions"] = self.questions.suggestions(plan.dataset)
            result["note"] = "I wasn't fully sure what you meant — here's my best reading, plus some questions I answer well."
        return result

    def overview(self, dataset: str | None = None) -> dict:
        ds_name = dataset or next(iter(self.store.datasets))
        return self.ask("overview insights", ds_name)

    def run_metric(self, metric: str, dataset: str | None = None, group_by: str | None = None,
                   filters: dict[str, list[str]] | None = None, period: str | None = None) -> dict:
        """Exact query without natural language (useful for other tools/agents)."""
        ds = self.store.datasets[dataset or next(iter(self.store.datasets))]
        if metric not in ds.metrics:
            raise KeyError(f"Unknown metric '{metric}'. Available: {list(ds.metrics)}")
        m = ds.metrics[metric]
        rng = self.store.date_range(ds)
        p = parse_period(period or "", rng[1], rng[0]) if rng else None
        df = self.store.rows(ds, p.start if p else None, p.end if p else None, filters)
        if group_by:
            col = ds.dimensions[group_by].column
            s = df.groupby(col)[m.column].agg(m.agg).sort_values(ascending=False) if len(df) else pd.Series(dtype=float)
            rows = [{"name": str(k), "value": float(v), "formatted": fmt(float(v), m, ds)} for k, v in s.items()]
        else:
            v = m.aggregate(df[m.column]) if len(df) else 0.0
            rows = [{"name": "total", "value": v, "formatted": fmt(v, m, ds)}]
        return {"metric": metric, "period": p.as_dict() if p else None, "filters": filters or {}, "rows": rows}

    # ------------------------------------------------------------ catalog
    def list_datasets(self) -> list[dict]:
        out = []
        for ds in self.store.datasets.values():
            rng = self.store.date_range(ds)
            out.append({
                "name": ds.name, "table": ds.table,
                "metrics": list(ds.metrics), "dimensions": list(ds.dimensions),
                "date_range": [str(rng[0]), str(rng[1])] if rng else None,
            })
        return out

    def describe(self, dataset: str) -> dict:
        ds = self.store.datasets[dataset]
        return {
            "name": ds.name,
            "metrics": {k: {"agg": m.agg, "column": m.column, "synonyms": m.synonyms} for k, m in ds.metrics.items()},
            "dimensions": {k: {"column": d.column, "synonyms": d.synonyms,
                               "sample_values": self.store.distinct_values(ds, k)[:15]} for k, d in ds.dimensions.items()},
            "example_questions": self.questions.suggestions(ds.name),
        }

    def add_csv(self, name: str, content: bytes) -> dict:
        df = pd.read_csv(io.BytesIO(content))
        ds = self.store.add_uploaded(name, df)
        return {"dataset": ds.name, "rows": len(df), "metrics": list(ds.metrics),
                "dimensions": list(ds.dimensions), "date_column": ds.date_column}


@lru_cache(maxsize=1)
def get_app() -> InsightApp:
    return InsightApp()
