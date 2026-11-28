"""
baselines.py
Baseline A: keyword rules only (the configured subject / content keywords).
Baseline B: traditional ML - TF-IDF features + nearest-centroid (Rocchio) linear classifier,
            trained on the configuration split + the category examples.
"""

from __future__ import annotations

from backend.services.email_cleaner import clean_email
from backend.services.keyword_matcher import keyword_classify
from backend.services.text_utils import TfidfVectorizer, cosine


class KeywordBaseline:
    name = "keyword"

    def __init__(self, categories: list[dict], fallback: str | None = "General Inquiry"):
        self.categories = categories
        self.fallback = fallback if any(c["name"] == fallback for c in categories) else None

    def predict(self, subject: str, body: str) -> dict:
        cleaned = clean_email(subject, body)
        return keyword_classify(cleaned["subject"], cleaned["body"], self.categories, self.fallback)


class TfidfBaseline:
    name = "tfidf"

    def __init__(self):
        self.vec = TfidfVectorizer()
        self.centroids: dict[str, dict[str, float]] = {}

    def fit(self, texts: list[str], labels: list[str]) -> "TfidfBaseline":
        self.vec.fit(texts)
        sums: dict[str, dict[str, float]] = {}
        for text, label in zip(texts, labels):
            v = self.vec.transform(text)
            acc = sums.setdefault(label, {})
            for k, x in v.items():
                acc[k] = acc.get(k, 0.0) + x
        self.centroids = sums
        return self

    def predict(self, subject: str, body: str) -> dict:
        cleaned = clean_email(subject, body)
        v = self.vec.transform(cleaned["text"])
        scores = {label: cosine(v, c) for label, c in self.centroids.items()}
        if not scores or max(scores.values()) == 0:
            return {"category": None, "confidence": 0.0, "reason": "no known words"}
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        best, s1 = ranked[0]
        s2 = ranked[1][1] if len(ranked) > 1 else 0.0
        conf = s1 / (s1 + s2) if s1 + s2 else 0.0
        return {"category": best, "confidence": round(conf, 3), "reason": f"cosine {s1:.3f}"}


def training_texts(categories: list[dict], config_emails: list[dict]) -> tuple[list[str], list[str]]:
    texts, labels = [], []
    for c in categories:
        for ex in c.get("examples", []):
            texts.append(ex)
            labels.append(c["name"])
    for e in config_emails:
        texts.append(clean_email(e["subject"], e["body"])["text"])
        labels.append(e["label_category"])
    return texts, labels
