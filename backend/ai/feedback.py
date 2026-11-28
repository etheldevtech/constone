"""
Fine tune: the AI learns from staff reviews without retraining the model.

1. Few-shot examples    Every approved or corrected ticket becomes a verified
                        example. For each new email the most similar examples
                        are put into the prompts.
2. Keyword suggestions  Words common in one category's reviewed emails but rare
                        elsewhere are suggested as new keyword hints.
3. Threshold tuning     Pick the confidence threshold from an evaluation report:
                        how many emails are automated vs. how accurate they are.
4. Export               The reviews as chat JSONL, for a real LoRA fine-tune later.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

from backend.ai.email_text import text_similarity, tokenize
from backend.ai.form_text import filled_form
from backend.db import get_db


def _shorten(text: str, limit: int = 450) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " ..."


# 1. Few-shot examples
def verified_examples(category_id: str | None = None, db=None) -> list[dict]:
    """Staff reviews marked use_as_example, optionally for one category."""
    return [c for c in (db or get_db()).corrections.all()
            if c.get("use_as_example", True)
            and (not category_id or c.get("final_category_id") == category_id)]


def examples_for_categories(email_text: str, categories: list[dict], k: int = 2,
                            db=None, use_feedback: bool = True) -> dict[str, list[str]]:
    """For each category id: up to k example emails, the ones most like this email first."""
    verified = verified_examples(db=db) if use_feedback else []
    out: dict[str, list[str]] = {}
    for cat in categories:
        pool = list(cat.get("examples", []))
        pool += [v["email_text"] for v in verified if v.get("final_category_id") == cat["id"]]
        pool = list(dict.fromkeys(p for p in pool if p))          # drop duplicates, keep order
        if email_text and len(pool) > k:
            pool.sort(key=lambda p: -text_similarity(email_text, p))
        out[cat["id"]] = [_shorten(p) for p in pool[:k]]
    return out


def example_filled_form(email_text: str, category_id: str, form: dict, db=None) -> str | None:
    """The most similar verified email + its correct form, shown to the fill-form agents."""
    candidates = [v for v in verified_examples(category_id, db=db)
                  if v.get("final_fields") and v.get("form_id") == form["id"]]
    if not candidates:
        return None
    best = max(candidates, key=lambda v: text_similarity(email_text, v["email_text"]))
    return f"EMAIL:\n{_shorten(best['email_text'], 700)}\n\n{filled_form(form, best['final_fields'])}"


# 2. Keyword suggestions
def suggest_keywords(category_id: str, top_n: int = 10, min_count: int = 2) -> list[dict]:
    """Words that are frequent in this category's emails and rare in others (log-odds ratio)."""
    db = get_db()
    cat = db.categories.get(category_id)
    existing = {k.lower() for k in cat.get("subject_keywords", []) + cat.get("content_keywords", [])}
    inside, outside = Counter(), Counter()
    n_in = n_out = 0
    texts = [(c["final_category_id"], c["email_text"]) for c in db.corrections.all()]
    texts += [(category_id, e) for e in cat.get("examples", [])]
    for cid, text in texts:
        if cid == category_id:
            inside.update(set(tokenize(text)))
            n_in += 1
        else:
            outside.update(set(tokenize(text)))
            n_out += 1
    scored = []
    for word, count in inside.items():
        too_short = len(word) < 3 and word[0] < "一"          # short English words; Chinese pairs are fine
        if count < min_count or word in existing or word.isdigit() or too_short:
            continue
        p_in = (count + 0.5) / (n_in + 1)
        p_out = (outside.get(word, 0) + 0.5) / (n_out + 1)
        scored.append({"keyword": word, "score": round(math.log(p_in / p_out), 3),
                       "in_category": count, "elsewhere": outside.get(word, 0)})
    scored.sort(key=lambda s: -s["score"])
    return scored[:top_n]


# 3. Threshold tuning
def coverage_curve(predictions: list[dict], thresholds: list[float] | None = None) -> list[dict]:
    """
    predictions: [{"true", "pred", "confidence"}]. For each threshold: the share
    of emails the AI would handle alone (coverage) and how accurate those are.
    """
    thresholds = thresholds or [round(0.05 * i, 2) for i in range(0, 20)]
    n = len(predictions) or 1
    curve = []
    for t in thresholds:
        auto = [p for p in predictions if (p.get("confidence") or 0) >= t]
        correct = sum(p["true"] == p["pred"] for p in auto)
        curve.append({"threshold": t, "coverage": round(len(auto) / n, 3),
                      "accuracy": round(correct / len(auto), 3) if auto else None,
                      "auto_handled": len(auto)})
    return curve


def best_threshold(curve: list[dict], target_accuracy: float = 0.95) -> dict:
    """The lowest threshold (= most emails automated) that still reaches the target accuracy."""
    ok = [c for c in curve if c["accuracy"] is not None and c["accuracy"] >= target_accuracy]
    if ok:
        return min(ok, key=lambda c: c["threshold"])
    valid = [c for c in curve if c["accuracy"] is not None]
    return max(valid, key=lambda c: (c["accuracy"], c["coverage"])) if valid else {"threshold": 0.6}


def tune_threshold(report: dict, target_accuracy: float = 0.95, apply: bool = False) -> dict:
    """Choose the threshold from the 'ai' results of an evaluation report; apply=True saves it."""
    ai = report.get("methods", {}).get("ai")
    if not ai:
        raise ValueError("report has no 'ai' method results")
    curve = coverage_curve([{"true": r["true"], "pred": r["pred"], "confidence": r.get("confidence", 0)}
                            for r in ai["rows"]])
    best = best_threshold(curve, target_accuracy)
    if apply:
        get_db().settings.update({"confidence_threshold": best["threshold"]})
    return {"target_accuracy": target_accuracy, "chosen": best, "curve": curve, "applied": apply}


# 4. Export and statistics
def export_training_jsonl(path: Path) -> dict:
    db = get_db()
    cats = {c["id"]: c for c in db.categories.all(include_deleted=True)}
    names = ", ".join(c["name"] for c in cats.values() if not c.get("is_deleted"))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        for c in verified_examples():
            cat = cats.get(c["final_category_id"])
            if not cat:
                continue
            row = {"messages": [
                {"role": "system", "content": f"Classify the help-desk email into one of: {names}."},
                {"role": "user", "content": c["email_text"]},
                {"role": "assistant", "content": f"CATEGORY: {cat['name']}\nCONFIDENCE: 95\n"
                                                  f"REASON: {c.get('note') or 'verified by staff'}"},
            ]}
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return {"path": str(path), "examples": n}


def review_stats() -> dict:
    rows = get_db().corrections.all()
    approved = sum(r["action"] == "approve" for r in rows)
    field_changes = Counter(f for r in rows for f in r.get("changed_fields", []))
    return {"reviews": len(rows), "approved_without_change": approved,
            "approval_rate": round(approved / len(rows), 3) if rows else None,
            "category_corrections": sum(bool(r.get("category_changed")) for r in rows),
            "most_corrected_fields": field_changes.most_common(10)}
