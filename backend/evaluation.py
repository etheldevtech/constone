"""
Evaluation: a controlled experiment that runs every method on the same
held-out test emails and writes a report.

    python -m backend evaluate                                  # keyword, tfidf, ai
    python -m backend evaluate --methods keyword,tfidf          # seconds, no Ollama needed
    python -m backend evaluate --methods ai --tags hard --limit 5

Methods
  keyword       Baseline A: keyword rules only
  tfidf         Baseline B: TF-IDF + nearest-centroid classifier
  ai            The proposed AI (2 marking + 2 fill-form agents + similar agent)
  ai_finetuned  The same AI + verified examples from the config split
                (simulated staff reviews: shows what the feedback loop adds)

The dataset is data/evaluation/dataset.json: split "config" trains / configures
the baselines, split "test" is the held-out test set. Reports are saved in
data/evaluation/reports/ as .json (every detail) and .md (readable).
"""

from __future__ import annotations

import json
import math
import shutil
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Callable

from backend import config
from backend.ai import feedback
from backend.ai.analyst import EmailAnalyst
from backend.ai.email_text import clean_email, cosine, keyword_hits, tokenize
from backend.ai.form_text import normalise_value, value_similarity
from backend.db import Database, get_db, read_json, write_json

EVAL_DIR = config.DATA_DIR / "evaluation"
DATASET = EVAL_DIR / "dataset.json"
REPORT_DIR = EVAL_DIR / "reports"
ALL_METHODS = ["keyword", "tfidf", "ai", "ai_finetuned"]
NO_CATEGORY = "(none)"


def load_dataset(path: Path = DATASET) -> list[dict]:
    return read_json(path)["emails"]


# Baselines
class KeywordBaseline:
    """Baseline A: the category with the highest keyword score wins; no keyword -> General Inquiry."""

    def __init__(self, categories: list[dict], fallback: str = "General Inquiry"):
        self.categories = categories
        self.fallback = fallback if any(c["name"] == fallback for c in categories) else None

    def predict(self, subject: str, body: str) -> dict:
        cleaned = clean_email(subject, body)
        hits = keyword_hits(cleaned["subject"], cleaned["body"], self.categories)
        if not hits:
            return {"category": self.fallback, "confidence": 0.0, "reason": "no keyword matched"}
        top = hits[0]
        return {"category": top["category"], "confidence": round(top["score"] / sum(h["score"] for h in hits), 3),
                "reason": f"matched keywords: {', '.join(top['subject_hits'] + top['content_hits'])}"}


class TfidfBaseline:
    """
    Baseline B (traditional machine learning): TF-IDF word weights and a
    nearest-centroid classifier, trained on the category examples + the config split.
    """

    def __init__(self, categories: list[dict], config_emails: list[dict]):
        texts = [ex for c in categories for ex in c.get("examples", [])]
        labels = [c["name"] for c in categories for _ in c.get("examples", [])]
        texts += [clean_email(e["subject"], e["body"])["text"] for e in config_emails]
        labels += [e["label_category"] for e in config_emails]

        doc_freq: Counter = Counter()
        for text in texts:
            doc_freq.update(set(tokenize(text)))
        self.idf = {t: math.log((1 + len(texts)) / (1 + n)) + 1 for t, n in doc_freq.items()}
        self.centroids: dict[str, dict[str, float]] = {}
        for text, label in zip(texts, labels):
            centroid = self.centroids.setdefault(label, {})
            for term, weight in self.vector(text).items():
                centroid[term] = centroid.get(term, 0.0) + weight

    def vector(self, text: str) -> dict[str, float]:
        """Sublinear TF-IDF vector with length 1."""
        vec = {t: (1 + math.log(n)) * self.idf[t] for t, n in Counter(tokenize(text)).items() if t in self.idf}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}

    def predict(self, subject: str, body: str) -> dict:
        v = self.vector(clean_email(subject, body)["text"])
        scores = {label: cosine(v, c) for label, c in self.centroids.items()}
        if not scores or max(scores.values()) == 0:
            return {"category": None, "confidence": 0.0, "reason": "no known words"}
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        best, s1 = ranked[0]
        s2 = ranked[1][1] if len(ranked) > 1 else 0.0
        return {"category": best, "confidence": round(s1 / (s1 + s2) if s1 + s2 else 0.0, 3),
                "reason": f"cosine {s1:.3f}"}


# Metrics (no scikit-learn needed)
def classification_report(y_true: list[str], y_pred: list[str | None], labels: list[str]) -> dict:
    """Accuracy, precision / recall / F1 per category, macro averages, confusion matrix."""
    y_pred = [p if p else NO_CATEGORY for p in y_pred]
    pred_labels = labels + ([NO_CATEGORY] if NO_CATEGORY in y_pred else [])
    matrix = {t: {p: 0 for p in pred_labels} for t in labels}
    for t, p in zip(y_true, y_pred):
        matrix.setdefault(t, {q: 0 for q in pred_labels})
        matrix[t][p] = matrix[t].get(p, 0) + 1

    per_class = {}
    for c in labels:
        tp = matrix.get(c, {}).get(c, 0)
        fp = sum(matrix[t].get(c, 0) for t in matrix if t != c)
        fn = sum(v for p, v in matrix.get(c, {}).items() if p != c)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_class[c] = {"precision": round(precision, 3), "recall": round(recall, 3),
                        "f1": round(f1, 3), "support": tp + fn}
    present = [c for c in labels if per_class[c]["support"] > 0]
    n_present = max(1, len(present))
    return {
        "n": len(y_true),
        "accuracy": round(sum(t == p for t, p in zip(y_true, y_pred)) / (len(y_true) or 1), 3),
        "macro_precision": round(sum(per_class[c]["precision"] for c in present) / n_present, 3),
        "macro_recall": round(sum(per_class[c]["recall"] for c in present) / n_present, 3),
        "macro_f1": round(sum(per_class[c]["f1"] for c in present) / n_present, 3),
        "per_class": per_class,
        "confusion_matrix": {"labels": pred_labels, "rows": matrix},
    }


def field_accuracy(rows: list[dict], match_threshold: float = 0.8) -> dict:
    """
    rows: [{"id", "true", "pred", "label_fields", "pred_fields"}]
    accuracy                        a wrong category counts all its labelled fields as wrong
    accuracy_when_category_correct  only emails whose category was right
    """
    total = correct = cond_total = cond_correct = 0
    per_field = defaultdict(lambda: [0, 0])
    errors = []
    for r in rows:
        for name, expected in (r.get("label_fields") or {}).items():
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
            per_field[f"{r['true']} / {name}"][0] += ok
            per_field[f"{r['true']} / {name}"][1] += 1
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


# Running the experiment
def _simulate_feedback(db: Database, config_emails: list[dict]) -> int:
    """Pretend staff reviewed the config-split emails: save them as verified examples."""
    categories = {c["name"]: c for c in db.categories.all()}
    n = 0
    for e in config_emails:
        cat = categories.get(e["label_category"])
        if not cat:
            continue
        fields = {}
        if cat.get("form_id") and e.get("label_fields"):
            for f in db.forms.get(cat["form_id"])["fields"]:
                fields[f["name"]] = normalise_value(e["label_fields"].get(f["name"]), f)[0]
        db.corrections.insert({
            "ticket_id": None, "email_id": e["id"], "action": "approve",
            "email_text": clean_email(e["subject"], e["body"])["text"],
            "final_category_id": cat["id"], "final_category": cat["name"],
            "form_id": cat.get("form_id"), "final_fields": fields, "use_as_example": True,
            "by": "evaluation", "note": "simulated review of config split"})
        n += 1
    return n


def run(methods: list[str] | None = None, limit: int | None = None, ids: list[str] | None = None,
        tags: list[str] | None = None, llm=None, save: bool = True,
        progress: Callable[[str], None] = print, dataset_path: Path = DATASET) -> dict:
    methods = methods or ["keyword", "tfidf", "ai"]
    unknown = set(methods) - set(ALL_METHODS)
    if unknown:
        raise ValueError(f"unknown methods: {unknown}")
    db = get_db()
    data = load_dataset(dataset_path)
    config_set = [e for e in data if e["split"] == "config"]
    test = [e for e in data if e["split"] == "test"]
    if ids:
        test = [e for e in test if e["id"] in ids]
    if tags:
        test = [e for e in test if set(tags) & set(e.get("tags", []))]
    if limit:
        test = test[:limit]
    categories = [c for c in db.categories.all() if c.get("active", True)]
    labels = [c["name"] for c in categories]
    settings = db.settings.get()

    report = {
        "id": datetime.now().strftime("eval_%Y%m%d_%H%M%S"),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "dataset": dataset_path.name, "n_test": len(test), "n_config": len(config_set),
        "categories": labels,
        "settings": {k: settings.get(k) for k in ("confidence_threshold", "similarity_threshold", "max_retries",
                                                  "few_shot_examples_per_category", "llm_model")},
        "methods": {},
    }

    # One predict(email) -> {"category", "confidence", "reason", ...} function per method
    predictors: dict[str, Callable[[dict], dict]] = {}
    temp_dirs: list[Path] = []
    if "keyword" in methods:
        keyword = KeywordBaseline(categories)
        predictors["keyword"] = lambda e: keyword.predict(e["subject"], e["body"])
    if "tfidf" in methods:
        tfidf = TfidfBaseline(categories, config_set)
        predictors["tfidf"] = lambda e: tfidf.predict(e["subject"], e["body"])
    for variant in ("ai", "ai_finetuned"):
        if variant not in methods:
            continue
        # A private copy of forms / categories / settings, so real staff reviews do not leak in
        tmp = Path(tempfile.mkdtemp(prefix="eval_db_"))
        temp_dirs.append(tmp)
        for name in ("forms", "categories", "settings"):
            if (db.data_dir / f"{name}.json").exists():
                shutil.copy(db.data_dir / f"{name}.json", tmp / f"{name}.json")
        private_db = Database(tmp)
        if variant == "ai_finetuned":
            progress(f"[{variant}] added {_simulate_feedback(private_db, config_set)} verified examples from the config split")
        analyst = EmailAnalyst(llm=llm, db=private_db, use_feedback=(variant == "ai_finetuned"))
        report["settings"]["llm_model"] = getattr(analyst.llm, "name", None)

        def predict_ai(e, analyst=analyst):
            r = analyst.analyze(e["subject"], e["body"], e.get("sender_name", ""),
                                e.get("sender_email", ""), e.get("received_at"))
            return {"category": r["category"], "confidence": r["confidence"], "reason": r["reason"],
                    "fields": r["fields"], "needs_review": r["needs_review"],
                    "review_reasons": r["review_reasons"], "llm_calls": r["llm_calls"],
                    "category_agreed": r["agents"]["category_check"]["passed"],
                    "category_rounds": r["agents"]["category_check"]["rounds"],
                    "form_similarity": r["agents"].get("form_check", {}).get("similarity"),
                    "marking": [{k: m.get(k) for k in ("agent", "attempt", "category", "confidence", "reason")}
                                for rnd in r["agents"]["marking"] for m in rnd]}
        predictors[variant] = predict_ai

    try:
        for name in methods:
            rows = []
            method_started = time.time()
            for i, e in enumerate(test, 1):
                started = time.time()
                try:
                    p, error = predictors[name](e), None
                except Exception as ex:          # one failing email must not stop the experiment
                    p, error = {"category": None, "confidence": 0.0, "reason": ""}, f"{type(ex).__name__}: {ex}"
                row = {"id": e["id"], "true": e["label_category"], "pred": p.get("category"),
                       "confidence": p.get("confidence", 0.0), "reason": p.get("reason", ""),
                       "tags": e.get("tags", []), "seconds": round(time.time() - started, 2),
                       "label_fields": e.get("label_fields", {}), "pred_fields": p.get("fields")}
                row.update({k: p[k] for k in ("needs_review", "review_reasons", "llm_calls", "category_agreed",
                                              "category_rounds", "form_similarity", "marking") if k in p})
                if error:
                    row["error"] = error
                rows.append(row)
                if name.startswith("ai") or i == len(test):
                    mark = "OK " if row["true"] == row["pred"] else "XX "
                    progress(f"[{name}] {i}/{len(test)} {mark}{e['id']}: {row['pred']} "
                             f"(conf {row['confidence']:.2f}, {row['seconds']}s)")

            n = max(1, len(rows))
            result = {
                "classification": classification_report([r["true"] for r in rows], [r["pred"] for r in rows], labels),
                "by_tag": accuracy_by_tag(rows),
                "avg_seconds_per_email": round((time.time() - method_started) / n, 3),
                "errors": sum("error" in r for r in rows),
                "rows": rows,
            }
            if name.startswith("ai"):
                curve = feedback.coverage_curve(rows)
                result.update({
                    "fields": field_accuracy(rows),
                    "coverage_curve": curve,
                    "suggested_threshold": feedback.best_threshold(curve),
                    "needs_review_rate": round(sum(bool(r.get("needs_review")) for r in rows) / n, 3),
                    "agents_agreement_rate": round(sum(bool(r.get("category_agreed")) for r in rows) / n, 3),
                    "avg_llm_calls": round(sum(r.get("llm_calls", 0) for r in rows) / n, 2),
                })
            report["methods"][name] = result
            c = result["classification"]
            progress(f"== {name}: accuracy {c['accuracy']:.3f}  macro-F1 {c['macro_f1']:.3f}")
    finally:
        for tmp in temp_dirs:
            shutil.rmtree(tmp, ignore_errors=True)

    report["summary"] = [{
        "method": name, "accuracy": m["classification"]["accuracy"],
        "macro_precision": m["classification"]["macro_precision"],
        "macro_recall": m["classification"]["macro_recall"], "macro_f1": m["classification"]["macro_f1"],
        "hard_case_accuracy": m["by_tag"].get("hard", {}).get("accuracy"),
        "chinese_accuracy": m["by_tag"].get("zh", {}).get("accuracy"),
        "field_accuracy": (m.get("fields") or {}).get("accuracy"),
        "avg_seconds": m["avg_seconds_per_email"],
    } for name, m in report["methods"].items()]

    if save:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        write_json(REPORT_DIR / f"{report['id']}.json", report)
        (REPORT_DIR / f"{report['id']}.md").write_text(to_markdown(report), encoding="utf-8")
        progress(f"report saved: {REPORT_DIR / (report['id'] + '.md')}")
    return report


# Reports
def to_markdown(report: dict) -> str:
    def fmt(v) -> str:
        return "-" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))

    lines = [f"# Evaluation report {report['id']}", "",
             f"- Created: {report['created_at']}",
             f"- Test emails: {report['n_test']} (config split: {report['n_config']})",
             f"- Settings: `{json.dumps(report['settings'], ensure_ascii=False)}`", "",
             "## Comparison", "",
             "| Method | Accuracy | Macro P | Macro R | Macro F1 | Hard cases | Chinese | Field acc. | s/email |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in report["summary"]:
        lines.append(f"| {r['method']} | {fmt(r['accuracy'])} | {fmt(r['macro_precision'])} | "
                     f"{fmt(r['macro_recall'])} | {fmt(r['macro_f1'])} | {fmt(r['hard_case_accuracy'])} | "
                     f"{fmt(r['chinese_accuracy'])} | {fmt(r['field_accuracy'])} | {fmt(r['avg_seconds'])} |")
    lines += ["", "Targets (report 3.D.3): accuracy >= 0.85, macro F1 >= 0.85, field accuracy >= 0.80.", ""]

    for name, m in report["methods"].items():
        c = m["classification"]
        lines += [f"## {name}", "", "| Category | Precision | Recall | F1 | Support |", "|---|---|---|---|---|"]
        for cat, s in c["per_class"].items():
            lines.append(f"| {cat} | {s['precision']:.3f} | {s['recall']:.3f} | {s['f1']:.3f} | {s['support']} |")
        cm = c["confusion_matrix"]
        short = [label.split(" ")[0][:10] for label in cm["labels"]]
        lines += ["", "Confusion matrix (rows = true, columns = predicted):", "",
                  "| true \\ pred | " + " | ".join(short) + " |", "|---" * (len(short) + 1) + "|"]
        for true_label, row in cm["rows"].items():
            lines.append(f"| {true_label} | " + " | ".join(str(row.get(p, 0)) for p in cm["labels"]) + " |")
        if "fields" in m:
            f = m["fields"]
            lines += ["", f"Field accuracy: {fmt(f['accuracy'])} over {f['labelled_fields']} labelled fields "
                          f"(when category correct: {fmt(f['accuracy_when_category_correct'])})",
                      f"Needs-review rate: {fmt(m['needs_review_rate'])} | marking agents agreed: "
                      f"{fmt(m['agents_agreement_rate'])} | avg LLM calls: {m['avg_llm_calls']} | "
                      f"suggested threshold: {m['suggested_threshold'].get('threshold')}"]
        wrong = [r for r in m["rows"] if r["true"] != r["pred"]]
        if wrong:
            lines += ["", "Misclassified:", ""]
            lines += [f"- {r['id']} true **{r['true']}** -> pred **{r['pred']}** "
                      f"(conf {r['confidence']:.2f}) {r.get('reason', '')[:150]}" for r in wrong]
        lines.append("")
    return "\n".join(lines)


def list_reports() -> list[dict]:
    """Saved reports, newest first (id, date, size and the comparison table)."""
    out = []
    for path in sorted(REPORT_DIR.glob("eval_*.json"), reverse=True):
        try:
            r = read_json(path)
            out.append({"id": r["id"], "created_at": r["created_at"], "n_test": r["n_test"],
                        "summary": r.get("summary", [])})
        except (OSError, json.JSONDecodeError, KeyError):
            continue
    return out


def load_report(report_id: str) -> dict:
    return read_json(REPORT_DIR / f"{Path(report_id).name}.json")
