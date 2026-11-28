"""
metrics.py
Classification and field-extraction metrics (no scikit-learn needed):
accuracy, per-class precision / recall / F1, macro averages, confusion matrix,
field extraction accuracy.
"""

from __future__ import annotations

from collections import defaultdict

from backend.services.similarity import value_similarity

NONE_LABEL = "(none)"


def classification_report(y_true: list[str], y_pred: list[str | None], labels: list[str]) -> dict:
    y_pred = [p if p else NONE_LABEL for p in y_pred]
    pred_labels = labels + ([NONE_LABEL] if NONE_LABEL in y_pred else [])
    matrix = {t: {p: 0 for p in pred_labels} for t in labels}
    for t, p in zip(y_true, y_pred):
        matrix.setdefault(t, {q: 0 for q in pred_labels})
        matrix[t][p] = matrix[t].get(p, 0) + 1

    per_class = {}
    for c in labels:
        tp = matrix.get(c, {}).get(c, 0)
        fp = sum(matrix[t].get(c, 0) for t in matrix if t != c)
        fn = sum(v for p, v in matrix.get(c, {}).items() if p != c)
        support = tp + fn
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / support if support else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_class[c] = {"precision": round(precision, 3), "recall": round(recall, 3),
                        "f1": round(f1, 3), "support": support}
    present = [c for c in labels if per_class[c]["support"] > 0]
    n = len(y_true) or 1
    return {
        "n": len(y_true),
        "accuracy": round(sum(t == p for t, p in zip(y_true, y_pred)) / n, 3),
        "macro_precision": round(sum(per_class[c]["precision"] for c in present) / max(1, len(present)), 3),
        "macro_recall": round(sum(per_class[c]["recall"] for c in present) / max(1, len(present)), 3),
        "macro_f1": round(sum(per_class[c]["f1"] for c in present) / max(1, len(present)), 3),
        "per_class": per_class,
        "confusion_matrix": {"labels": pred_labels, "rows": matrix},
    }


def field_accuracy(rows: list[dict], match_threshold: float = 0.8) -> dict:
    """
    rows: [{"true", "pred", "label_fields": {...}, "pred_fields": {...}}]
    overall     - wrong category counts every labelled field as wrong
    conditional - only emails whose category was correct
    """
    total = correct = cond_total = cond_correct = 0
    per_field = defaultdict(lambda: [0, 0])
    errors = []
    for r in rows:
        labels = r.get("label_fields") or {}
        for name, expected in labels.items():
            total += 1
            ok = False
            if r["true"] == r["pred"]:
                got = (r.get("pred_fields") or {}).get(name)
                ok = value_similarity(got, expected) >= match_threshold
                cond_total += 1
                cond_correct += ok
                if not ok:
                    errors.append({"email": r["id"], "field": name, "expected": expected, "got": got})
            correct += ok
            key = f"{r['true']} / {name}"
            per_field[key][0] += ok
            per_field[key][1] += 1
    return {
        "labelled_fields": total,
        "accuracy": round(correct / total, 3) if total else None,
        "accuracy_when_category_correct": round(cond_correct / cond_total, 3) if cond_total else None,
        "per_field": {k: round(c / t, 3) for k, (c, t) in sorted(per_field.items())},
        "errors": errors,
    }


def accuracy_by_tag(rows: list[dict]) -> dict:
    groups = defaultdict(lambda: [0, 0])
    for r in rows:
        for tag in (r.get("tags") or []) + ["all"]:
            groups[tag][0] += r["true"] == r["pred"]
            groups[tag][1] += 1
    return {t: {"accuracy": round(c / n, 3), "n": n} for t, (c, n) in sorted(groups.items())}
