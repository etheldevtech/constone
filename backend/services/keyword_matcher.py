"""
keyword_matcher.py
Keyword finding & pairing (keyword -> category).

Used in two ways:
  1. Baseline A in the evaluation (category = most keyword hits; rule-based approach).
  2. A *supporting hint* for the AI ("the email mentions 'printer' -> Printer Issue"),
     never as the deciding rule.
"""

from __future__ import annotations

import re

SUBJECT_WEIGHT = 2.0
CONTENT_WEIGHT = 1.0


def _contains(text: str, keyword: str) -> bool:
    kw = keyword.strip().lower()
    if not kw:
        return False
    if re.search(r"[一-鿿]", kw):          # Chinese: plain substring
        return kw in text
    return re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", text) is not None


def keyword_hits(subject: str, body: str, categories: list[dict]) -> list[dict]:
    """
    Returns a list sorted by score:
    [{"category_id", "category", "score", "subject_hits": [...], "content_hits": [...]}]
    Only categories with at least one hit are returned.
    """
    s, b = (subject or "").lower(), (body or "").lower()
    results = []
    for c in categories:
        sh = [k for k in c.get("subject_keywords", []) if _contains(s, k)]
        # content keywords are searched in subject + body
        ch = [k for k in c.get("content_keywords", []) if _contains(b, k) or _contains(s, k)]
        score = SUBJECT_WEIGHT * len(sh) + CONTENT_WEIGHT * len(ch)
        if score > 0:
            results.append({"category_id": c["id"], "category": c["name"], "score": score,
                            "subject_hits": sh, "content_hits": ch})
    results.sort(key=lambda r: -r["score"])
    return results


def keyword_classify(subject: str, body: str, categories: list[dict],
                     fallback: str | None = None) -> dict:
    """Baseline A: highest keyword score wins; no hit -> fallback (or None)."""
    hits = keyword_hits(subject, body, categories)
    if not hits:
        return {"category": fallback, "confidence": 0.0, "reason": "no keyword matched"}
    top = hits[0]
    total = sum(h["score"] for h in hits)
    words = top["subject_hits"] + top["content_hits"]
    return {"category": top["category"], "confidence": round(top["score"] / total, 3),
            "reason": f"matched keywords: {', '.join(words)}"}


def format_hints(hits: list[dict], limit: int = 3) -> str:
    if not hits:
        return "No configured keywords were found in this email."
    lines = []
    for h in hits[:limit]:
        words = ", ".join(dict.fromkeys(h["subject_hits"] + h["content_hits"]))
        lines.append(f"- '{words}' are keywords of {h['category']}")
    return "\n".join(lines)
