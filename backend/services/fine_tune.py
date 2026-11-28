"""
fine_tune.py  (Week 7: AI Fine tune)

The model is improved WITHOUT retraining weights (works with any local Ollama model):

  1. Few-shot retrieval  - every staff approval/correction becomes a verified example.
                           For each new email the most similar verified examples are put
                           in the prompt (category examples + one filled form example).
  2. Keyword suggestion  - words that are frequent in a category's corrected emails but
                           rare elsewhere are suggested as new keyword hints.
  3. Threshold tuning    - choose the confidence threshold from the evaluation results
                           (coverage vs accuracy curve).
  4. Dataset export      - corrections exported as chat JSONL so a real LoRA fine-tune
                           (e.g. Unsloth -> GGUF -> Ollama) can be done later if needed.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

from backend.services.form_parser import render_filled_form
from backend.services.text_utils import text_cosine, tokenize
from backend.storage.db import get_db

MAX_EXAMPLE_CHARS = 450


def _short(text: str, n: int = MAX_EXAMPLE_CHARS) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + " ..."


# 1. Few-shot retrieval
def verified_examples(category_id: str | None = None, db=None) -> list[dict]:
    """Corrections marked use_as_example (approved or corrected by staff)."""
    out = []
    for c in (db or get_db()).corrections.all():
        if not c.get("use_as_example", True):
            continue
        if category_id and c.get("final_category_id") != category_id:
            continue
        out.append(c)
    return out


def select_category_examples(email_text: str, categories: list[dict], k: int = 2,
                             db=None, use_feedback: bool = True) -> dict[str, list[str]]:
    """category_id -> up to k example texts most similar to this email."""
    verified = verified_examples(db=db) if use_feedback else []
    out: dict[str, list[str]] = {}
    for cat in categories:
        pool = list(cat.get("examples", []))
        pool += [v["email_text"] for v in verified if v.get("final_category_id") == cat["id"]]
        pool = list(dict.fromkeys(p for p in pool if p))
        if email_text and len(pool) > k:
            pool.sort(key=lambda p: -text_cosine(email_text, p))
        out[cat["id"]] = [_short(p) for p in pool[:k]]
    return out


def select_form_example(email_text: str, category_id: str, form: dict, db=None) -> str | None:
    """One verified (email -> filled form) demonstration for the fill-form agents."""
    candidates = [v for v in verified_examples(category_id, db=db)
                  if v.get("final_fields") and v.get("form_id") == form["id"]]
    if not candidates:
        return None
    best = max(candidates, key=lambda v: text_cosine(email_text, v["email_text"]))
    return f"EMAIL:\n{_short(best['email_text'], 700)}\n\n{render_filled_form(form, best['final_fields'])}"


# 2. Keyword suggestion
def suggest_keywords(category_id: str, top_n: int = 10, min_count: int = 2) -> list[dict]:
    db = get_db()
    cat = db.categories.get(category_id)
    existing = {k.lower() for k in cat.get("subject_keywords", []) + cat.get("content_keywords", [])}
    inside, outside = Counter(), Counter()
    n_in = n_out = 0
    texts = [(c["final_category_id"], c["email_text"]) for c in db.corrections.all()]
    texts += [(category_id, e) for e in cat.get("examples", [])]
    for cid, text in texts:
        toks = set(tokenize(text))
        if cid == category_id:
            inside.update(toks)
            n_in += 1
        else:
            outside.update(toks)
            n_out += 1
    scored = []
    for tok, c in inside.items():
        if c < min_count or tok in existing or tok.isdigit() or len(tok) < 3 and not tok[0] >= "一":
            continue
        # smoothed log-odds ratio
        p_in = (c + 0.5) / (n_in + 1)
        p_out = (outside.get(tok, 0) + 0.5) / (n_out + 1)
        scored.append({"keyword": tok, "score": round(math.log(p_in / p_out), 3),
                       "in_category": c, "elsewhere": outside.get(tok, 0)})
    scored.sort(key=lambda s: -s["score"])
    return scored[:top_n]


# 3. Threshold tuning
def coverage_accuracy_curve(predictions: list[dict], thresholds: list[float] | None = None) -> list[dict]:
    """predictions: [{"true": str, "pred": str, "confidence": float}]"""
    thresholds = thresholds or [round(0.05 * i, 2) for i in range(0, 20)]
    curve = []
    n = len(predictions) or 1
    for t in thresholds:
        auto = [p for p in predictions if (p.get("confidence") or 0) >= t]
        correct = sum(p["true"] == p["pred"] for p in auto)
        curve.append({"threshold": t, "coverage": round(len(auto) / n, 3),
                      "accuracy": round(correct / len(auto), 3) if auto else None,
                      "auto_handled": len(auto)})
    return curve


def best_threshold(curve: list[dict], target_accuracy: float = 0.95) -> dict:
    """Lowest threshold (= most emails automated) whose accuracy reaches the target."""
    ok = [c for c in curve if c["accuracy"] is not None and c["accuracy"] >= target_accuracy]
    if ok:
        return min(ok, key=lambda c: c["threshold"])
    valid = [c for c in curve if c["accuracy"] is not None]
    return max(valid, key=lambda c: (c["accuracy"], c["coverage"])) if valid else {"threshold": 0.6}


def tune_threshold_from_report(report: dict, target_accuracy: float = 0.95, apply: bool = False) -> dict:
    ai = report.get("methods", {}).get("ai")
    if not ai:
        raise ValueError("report has no 'ai' method results")
    preds = [{"true": r["true"], "pred": r["pred"], "confidence": r.get("confidence", 0)}
             for r in ai["rows"]]
    curve = coverage_accuracy_curve(preds)
    best = best_threshold(curve, target_accuracy)
    if apply:
        get_db().settings.update({"confidence_threshold": best["threshold"]})
    return {"target_accuracy": target_accuracy, "chosen": best, "curve": curve, "applied": apply}


# 4. Dataset export (optional real fine-tune)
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


def correction_stats() -> dict:
    rows = get_db().corrections.all()
    total = len(rows)
    approved = sum(r["action"] == "approve" for r in rows)
    cat_changed = sum(bool(r.get("category_changed")) for r in rows)
    field_changes = Counter(f for r in rows for f in r.get("changed_fields", []))
    return {"reviews": total, "approved_without_change": approved,
            "approval_rate": round(approved / total, 3) if total else None,
            "category_corrections": cat_changed,
            "most_corrected_fields": field_changes.most_common(10)}
