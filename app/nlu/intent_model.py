"""The in-house language model: TF-IDF (word + character n-grams) + calibrated logistic regression.

* Trained from scratch at startup on the synthetic corpus (a few seconds, no GPU, no downloads).
* Learns from users: every correction sent to /api/feedback is stored and the model is retrained with those
  examples weighted higher, so it adapts to the team's own phrasing over time.
"""
from __future__ import annotations

import json
import os
import threading
import time

import joblib
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import cross_val_score
from sklearn.pipeline import FeatureUnion, Pipeline

from .training_data import generate

DATA_DIR = os.environ.get("IE_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "..", "data"))
MODEL_PATH = os.path.join(DATA_DIR, "intent_model.joblib")
FEEDBACK_PATH = os.path.join(DATA_DIR, "feedback.jsonl")
FEEDBACK_WEIGHT = 6.0

INTENTS = ["overview", "aggregate", "breakdown", "top_n", "trend", "compare", "distribution", "correlation",
           "anomaly", "forecast", "show_rows", "describe", "list_tables", "help"]


def _pipeline() -> Pipeline:
    feats = FeatureUnion([
        ("word", TfidfVectorizer(analyzer="word", ngram_range=(1, 3), token_pattern=r"[A-Za-z]+", sublinear_tf=True, min_df=1)),
        ("char", TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 5), sublinear_tf=True, min_df=2)),
    ])
    return Pipeline([("feats", feats), ("clf", LogisticRegression(C=8.0, max_iter=3000, class_weight="balanced"))])


class IntentModel:
    def __init__(self) -> None:
        self.pipe: Pipeline | None = None
        self.meta: dict = {}
        self._lock = threading.Lock()
        self._train_lock = threading.Lock()

    # ------------------------------------------------------------ training
    def _feedback(self) -> tuple[list[str], list[str]]:
        X, y = [], []
        if os.path.exists(FEEDBACK_PATH):
            with open(FEEDBACK_PATH) as f:
                for line in f:
                    try:
                        r = json.loads(line)
                        if r.get("intent") in INTENTS and r.get("masked"):
                            X.append(r["masked"])
                            y.append(r["intent"])
                    except json.JSONDecodeError:
                        continue
        return X, y

    def train(self, evaluate: bool = False) -> dict:
        t0 = time.time()
        X, y = generate()
        fx, fy = self._feedback()
        w = np.ones(len(X) + len(fx))
        w[len(X):] = FEEDBACK_WEIGHT
        pipe = _pipeline()
        pipe.fit(X + fx, y + fy, clf__sample_weight=w)
        meta = {"trained_at": time.strftime("%Y-%m-%d %H:%M:%S"), "examples": len(X), "feedback_examples": len(fx),
                "intents": INTENTS, "train_seconds": round(time.time() - t0, 2)}
        if evaluate:
            meta["cv_accuracy"] = round(float(np.mean(cross_val_score(_pipeline(), X, y, cv=4))), 3)
        with self._lock:
            self.pipe, self.meta = pipe, meta
        os.makedirs(DATA_DIR, exist_ok=True)
        joblib.dump({"pipe": pipe, "meta": meta}, MODEL_PATH)
        return meta

    def load_or_train(self) -> dict:
        with self._train_lock:
            if self.pipe is not None:
                return self.meta
            return self._load_or_train()

    def _load_or_train(self) -> dict:
        if os.path.exists(MODEL_PATH):
            try:
                obj = joblib.load(MODEL_PATH)
                self.pipe, self.meta = obj["pipe"], obj["meta"]
                return self.meta
            except Exception:  # noqa: BLE001 — stale pickle from another sklearn version
                pass
        return self.train()

    # ------------------------------------------------------------ inference
    def predict(self, masked: str) -> tuple[str, float, list[tuple[str, float]]]:
        if self.pipe is None:
            self.load_or_train()
        proba = self.pipe.predict_proba([masked])[0]
        classes = self.pipe.classes_
        order = np.argsort(proba)[::-1]
        ranked = [(str(classes[i]), float(proba[i])) for i in order[:3]]
        return ranked[0][0], ranked[0][1], ranked

    def add_feedback(self, question: str, masked: str, intent: str) -> dict:
        if intent not in INTENTS:
            raise ValueError(f"Unknown intent '{intent}'")
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(FEEDBACK_PATH, "a") as f:
            f.write(json.dumps({"question": question, "masked": masked, "intent": intent, "ts": time.time()}) + "\n")
        return self.train()


model = IntentModel()
