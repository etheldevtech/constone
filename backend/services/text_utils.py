"""
text_utils.py
Small text helpers (no external libraries): tokenising English + Chinese,
TF-IDF vectors and cosine similarity.
"""

from __future__ import annotations

import math
import re
from collections import Counter

STOPWORDS = set("""
a an the and or but if then else of to in on at by for with from as is are was were be been being
i me my we our you your he she it they them their this that these those there here have has had do
does did can could will would shall should may might must not no yes please thanks thank hi hello dear
regards best kind so also just very about into after before up down out over again any all some
""".split())


def tokenize(text: str) -> list[str]:
    """English words (lower-case, no stopwords) + Chinese character bigrams."""
    text = (text or "").lower()
    tokens = [w for w in re.findall(r"[a-z][a-z0-9\-]+|\d+", text) if w not in STOPWORDS]
    for run in re.findall(r"[一-鿿]+", text):
        if len(run) == 1:
            tokens.append(run)
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def tf_vector(text: str) -> dict[str, float]:
    return dict(Counter(tokenize(text)))


def text_cosine(a: str, b: str) -> float:
    return cosine(tf_vector(a), tf_vector(b))


class TfidfVectorizer:
    def __init__(self, sublinear_tf: bool = True):
        self.idf: dict[str, float] = {}
        self.sublinear_tf = sublinear_tf

    def fit(self, docs: list[str]) -> "TfidfVectorizer":
        n = len(docs)
        df: Counter = Counter()
        for d in docs:
            df.update(set(tokenize(d)))
        self.idf = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items()}
        return self

    def transform(self, doc: str) -> dict[str, float]:
        tf = Counter(tokenize(doc))
        vec = {}
        for t, c in tf.items():
            if t in self.idf:
                w = (1 + math.log(c)) if self.sublinear_tf else c
                vec[t] = w * self.idf[t]
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}
