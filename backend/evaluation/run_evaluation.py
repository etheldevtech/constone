"""
run_evaluation.py  (Objective O6 - controlled experiment)

Runs every method on the same held-out test set and writes a report:

    python -m backend.evaluation.run_evaluation                       # keyword + tfidf + ai
    python -m backend.evaluation.run_evaluation --methods keyword,tfidf
    python -m backend.evaluation.run_evaluation --methods ai,ai_finetuned --limit 10
    python -m backend.evaluation.run_evaluation --tags hard

Methods
  keyword       Baseline A - keyword rules only
  tfidf         Baseline B - TF-IDF + nearest-centroid classifier
  ai            Proposed full-content AI (2 marking + 2 fill-form agents + similar agent)
  ai_finetuned  Same AI + verified examples from the config split (simulated staff
                corrections) -> shows the effect of the Week 7 feedback loop
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from backend import config
from backend.evaluation.baselines import KeywordBaseline, TfidfBaseline, training_texts
from backend.evaluation.metrics import accuracy_by_tag, classification_report, field_accuracy
from backend.services import fine_tune
from backend.services.analyst import EmailAnalyst
from backend.services.email_cleaner import clean_email
from backend.services.form_parser import normalise_value
from backend.services.llm import LLM
from backend.storage.db import Database, get_db

EVAL_DIR = config.DATA_DIR / "evaluation"
DATASET = EVAL_DIR / "dataset.json"
REPORT_DIR = EVAL_DIR / "reports"
ALL_METHODS = ["keyword", "tfidf", "ai", "ai_finetuned"]


def load_dataset(path: Path = DATASET) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)["emails"]


def _isolated_db(source: Database) -> tuple[Database, Path]:
    """Copy forms / categories / settings to a temp folder: no staff corrections leak in."""
    tmp = Path(tempfile.mkdtemp(prefix="eval_db_"))
    for name in ("forms", "categories", "settings"):
        src = source.data_dir / f"{name}.json"
        if src.exists():
            shutil.copy(src, tmp / f"{name}.json")
    return Database(tmp), tmp


def _simulate_feedback(db: Database, config_emails: list[dict]) -> int:
    """Pretend staff reviewed the config-split emails: store them as verified examples."""
    cats = {c["name"]: c for c in db.categories.all()}
    n = 0
    for e in config_emails:
        cat = cats.get(e["label_category"])
        if not cat:
            continue
        fields = {}
        if cat.get("form_id") and e.get("label_fields"):
            form = db.forms.get(cat["form_id"])
            for f in form["fields"]:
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
        tags: list[str] | None = None, llm: LLM | None = None, save: bool = True,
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

    report = {
        "id": datetime.now().strftime("eval_%Y%m%d_%H%M%S"),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "dataset": str(dataset_path.name), "n_test": len(test), "n_config": len(config_set),
        "categories": labels, "settings": {k: db.settings.get().get(k) for k in (
            "confidence_threshold", "similarity_threshold", "max_retries",
            "few_shot_examples_per_category", "llm_model")},
        "methods": {},
    }
    predictors: dict[str, Callable[[dict], dict]] = {}
    cleanup: list[Path] = []

    if "keyword" in methods:
        kb = KeywordBaseline(categories)
        predictors["keyword"] = lambda e: kb.predict(e["subject"], e["body"])
    if "tfidf" in methods:
        tb = TfidfBaseline().fit(*training_texts(categories, config_set))
        predictors["tfidf"] = lambda e: tb.predict(e["subject"], e["body"])
    for variant in ("ai", "ai_finetuned"):
        if variant not in methods:
            continue
        iso, tmp = _isolated_db(db)
        cleanup.append(tmp)
        if variant == "ai_finetuned":
            n = _simulate_feedback(iso, config_set)
            progress(f"[{variant}] added {n} verified examples from the config split")
        analyst = EmailAnalyst(llm=llm, db=iso, use_feedback=(variant == "ai_finetuned"))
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
            t_method = time.time()
            for i, e in enumerate(test, 1):
                t0 = time.time()
                try:
                    p = predictors[name](e)
                    err = None
                except Exception as ex:   # one failing email must not stop the experiment
                    p, err = {"category": None, "confidence": 0.0, "reason": ""}, f"{type(ex).__name__}: {ex}"
                row = {"id": e["id"], "true": e["label_category"], "pred": p.get("category"),
                       "confidence": p.get("confidence", 0.0), "reason": p.get("reason", ""),
                       "tags": e.get("tags", []), "seconds": round(time.time() - t0, 2),
                       "label_fields": e.get("label_fields", {}), "pred_fields": p.get("fields")}
                for k in ("needs_review", "review_reasons", "llm_calls", "category_agreed",
                          "category_rounds", "form_similarity", "marking"):
                    if k in p:
                        row[k] = p[k]
                if err:
                    row["error"] = err
                rows.append(row)
                mark = "OK " if row["true"] == row["pred"] else "XX "
                if name.startswith("ai") or i == len(test):
                    progress(f"[{name}] {i}/{len(test)} {mark}{e['id']}: {row['pred']} "
                             f"(conf {row['confidence']:.2f}, {row['seconds']}s)")
            result = {
                "classification": classification_report([r["true"] for r in rows],
                                                         [r["pred"] for r in rows], labels),
                "by_tag": accuracy_by_tag(rows),
                "avg_seconds_per_email": round((time.time() - t_method) / max(1, len(rows)), 3),
                "errors": sum("error" in r for r in rows),
                "rows": rows,
            }
            if name.startswith("ai"):
                result["fields"] = field_accuracy(rows)
                curve = fine_tune.coverage_accuracy_curve(rows)
                result["coverage_curve"] = curve
                result["suggested_threshold"] = fine_tune.best_threshold(curve)
                result["needs_review_rate"] = round(sum(bool(r.get("needs_review")) for r in rows) / max(1, len(rows)), 3)
                result["agents_agreement_rate"] = round(sum(bool(r.get("category_agreed")) for r in rows) / max(1, len(rows)), 3)
                result["avg_llm_calls"] = round(sum(r.get("llm_calls", 0) for r in rows) / max(1, len(rows)), 2)
            report["methods"][name] = result
            c = result["classification"]
            progress(f"== {name}: accuracy {c['accuracy']:.3f}  macro-F1 {c['macro_f1']:.3f}")
    finally:
        for tmp in cleanup:
            shutil.rmtree(tmp, ignore_errors=True)

    report["summary"] = summary_table(report)
    if save:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        with open(REPORT_DIR / f"{report['id']}.json", "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
        (REPORT_DIR / f"{report['id']}.md").write_text(to_markdown(report), encoding="utf-8")
        progress(f"report saved: {REPORT_DIR / (report['id'] + '.md')}")
    return report


def summary_table(report: dict) -> list[dict]:
    out = []
    for name, m in report["methods"].items():
        c = m["classification"]
        out.append({
            "method": name, "accuracy": c["accuracy"], "macro_precision": c["macro_precision"],
            "macro_recall": c["macro_recall"], "macro_f1": c["macro_f1"],
            "hard_case_accuracy": m["by_tag"].get("hard", {}).get("accuracy"),
            "chinese_accuracy": m["by_tag"].get("zh", {}).get("accuracy"),
            "field_accuracy": (m.get("fields") or {}).get("accuracy"),
            "avg_seconds": m["avg_seconds_per_email"],
        })
    return out


def _fmt(v) -> str:
    return "-" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))


def to_markdown(report: dict) -> str:
    L = [f"# Evaluation report {report['id']}", "",
         f"- Created: {report['created_at']}",
         f"- Test emails: {report['n_test']} (config split: {report['n_config']})",
         f"- Settings: `{json.dumps(report['settings'], ensure_ascii=False)}`", "",
         "## Comparison", "",
         "| Method | Accuracy | Macro P | Macro R | Macro F1 | Hard cases | Chinese | Field acc. | s/email |",
         "|---|---|---|---|---|---|---|---|---|"]
    for r in report["summary"]:
        L.append(f"| {r['method']} | {_fmt(r['accuracy'])} | {_fmt(r['macro_precision'])} | "
                 f"{_fmt(r['macro_recall'])} | {_fmt(r['macro_f1'])} | {_fmt(r['hard_case_accuracy'])} | "
                 f"{_fmt(r['chinese_accuracy'])} | {_fmt(r['field_accuracy'])} | {_fmt(r['avg_seconds'])} |")
    L += ["", "Targets (report 3.D.3): accuracy >= 0.85, macro F1 >= 0.85, field accuracy >= 0.80.", ""]
    for name, m in report["methods"].items():
        c = m["classification"]
        L += [f"## {name}", "", "| Category | Precision | Recall | F1 | Support |", "|---|---|---|---|---|"]
        for cat, s in c["per_class"].items():
            L.append(f"| {cat} | {s['precision']:.3f} | {s['recall']:.3f} | {s['f1']:.3f} | {s['support']} |")
        cm = c["confusion_matrix"]
        short = [l.split(" ")[0][:10] for l in cm["labels"]]
        L += ["", "Confusion matrix (rows = true, columns = predicted):", "",
              "| true \\ pred | " + " | ".join(short) + " |", "|---" * (len(short) + 1) + "|"]
        for t, row in cm["rows"].items():
            L.append(f"| {t} | " + " | ".join(str(row.get(p, 0)) for p in cm["labels"]) + " |")
        if "fields" in m:
            f = m["fields"]
            L += ["", f"Field accuracy: {_fmt(f['accuracy'])} over {f['labelled_fields']} labelled fields "
                      f"(when category correct: {_fmt(f['accuracy_when_category_correct'])})",
                  f"Needs-review rate: {_fmt(m['needs_review_rate'])} | marking agents agreed: "
                  f"{_fmt(m['agents_agreement_rate'])} | avg LLM calls: {m['avg_llm_calls']} | "
                  f"suggested threshold: {m['suggested_threshold'].get('threshold')}"]
        wrong = [r for r in m["rows"] if r["true"] != r["pred"]]
        if wrong:
            L += ["", "Misclassified:", ""]
            for r in wrong:
                L.append(f"- {r['id']} true **{r['true']}** -> pred **{r['pred']}** "
                         f"(conf {r['confidence']:.2f}) {r.get('reason', '')[:150]}")
        L.append("")
    return "\n".join(L)


def list_reports() -> list[dict]:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for p in sorted(REPORT_DIR.glob("eval_*.json"), reverse=True):
        try:
            with open(p, encoding="utf-8") as f:
                r = json.load(f)
            out.append({"id": r["id"], "created_at": r["created_at"], "n_test": r["n_test"],
                        "summary": r.get("summary", [])})
        except (OSError, json.JSONDecodeError, KeyError):
            continue
    return out


def load_report(report_id: str) -> dict:
    path = REPORT_DIR / f"{Path(report_id).name}.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows console + Chinese
    ap = argparse.ArgumentParser(description="Evaluate category marking + form filling")
    ap.add_argument("--methods", default="keyword,tfidf,ai", help=f"comma list of {ALL_METHODS}")
    ap.add_argument("--limit", type=int, help="only the first N test emails")
    ap.add_argument("--ids", help="comma list of email ids, e.g. T01,T13")
    ap.add_argument("--tags", help="only emails with these tags, e.g. hard,zh")
    a = ap.parse_args()
    rep = run(methods=a.methods.split(","), limit=a.limit,
              ids=a.ids.split(",") if a.ids else None, tags=a.tags.split(",") if a.tags else None)
    print()
    print("## " + to_markdown(rep).split("\n## ")[1])   # the comparison table
