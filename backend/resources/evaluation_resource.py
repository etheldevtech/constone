"""
evaluation_resource.py  (Week 2 AI marking evaluation + Week 7 AI fine tune)

Evaluation
  POST /api/evaluation/run               {methods:[keyword,tfidf,ai,ai_finetuned], limit, ids, tags}
                                         -> background job (GET /api/jobs/<id>)
  GET  /api/evaluation/reports           list
  GET  /api/evaluation/reports/<id>      full report (?format=markdown)
  GET  /api/evaluation/dataset           labelled dataset

Fine tune
  GET  /api/finetune/stats               review / correction statistics
  GET  /api/finetune/examples            verified examples (?category_id=)
  POST /api/finetune/threshold           {report_id, target_accuracy, apply} -> best threshold
  POST /api/finetune/export              -> corrections as chat JSONL (for optional LoRA)

Settings
  GET  /api/settings
  PUT  /api/settings                     partial update
  GET  /api/health
"""

from flask import Blueprint, Response, jsonify, request

from backend import config
from backend.resources.common import body, start_job
from backend.services import fine_tune
from backend.services.form_service import ValidationError
from backend.storage.db import DEFAULT_SETTINGS, get_db

evaluation_bp = Blueprint("evaluation", __name__, url_prefix="/api/evaluation")
finetune_bp = Blueprint("finetune", __name__, url_prefix="/api/finetune")
system_bp = Blueprint("system", __name__, url_prefix="/api")


# Evaluation
@evaluation_bp.post("/run")
def run_evaluation():
    from backend.evaluation import run_evaluation as ev
    d = body()

    def work(log):
        rep = ev.run(methods=d.get("methods"), limit=d.get("limit"), ids=d.get("ids"),
                     tags=d.get("tags"), progress=log)
        return {"report_id": rep["id"], "summary": rep["summary"]}

    return jsonify(start_job("evaluation", work)), 202


@evaluation_bp.get("/reports")
def reports():
    from backend.evaluation import run_evaluation as ev
    return jsonify(ev.list_reports())


@evaluation_bp.get("/reports/<report_id>")
def report(report_id):
    from backend.evaluation import run_evaluation as ev
    try:
        rep = ev.load_report(report_id)
    except FileNotFoundError:
        from backend.storage.json_store import NotFoundError
        raise NotFoundError(report_id)
    if request.args.get("format") == "markdown":
        return Response(ev.to_markdown(rep), mimetype="text/markdown")
    return jsonify(rep)


@evaluation_bp.get("/dataset")
def dataset():
    from backend.evaluation import run_evaluation as ev
    return jsonify(ev.load_dataset())


# Fine tune
@finetune_bp.get("/stats")
def stats():
    return jsonify(fine_tune.correction_stats())


@finetune_bp.get("/examples")
def examples():
    return jsonify(fine_tune.verified_examples(request.args.get("category_id")))


@finetune_bp.post("/threshold")
def threshold():
    from backend.evaluation import run_evaluation as ev
    d = body()
    rid = d.get("report_id") or next((r["id"] for r in ev.list_reports()), None)
    if not rid:
        raise ValidationError("no evaluation report found; run an evaluation with method 'ai' first")
    return jsonify(fine_tune.tune_threshold_from_report(
        ev.load_report(rid), target_accuracy=float(d.get("target_accuracy", 0.95)),
        apply=bool(d.get("apply", False))))


@finetune_bp.post("/export")
def export():
    path = config.DATA_DIR / "finetune" / "training.jsonl"
    return jsonify(fine_tune.export_training_jsonl(path))


# Settings / health
@system_bp.get("/settings")
def get_settings():
    return jsonify(get_db().settings.get())


@system_bp.put("/settings")
@system_bp.patch("/settings")
def update_settings():
    d = body()
    unknown = set(d) - set(DEFAULT_SETTINGS)
    if unknown:
        raise ValidationError(f"unknown settings: {sorted(unknown)}")
    for key in ("confidence_threshold", "similarity_threshold"):
        if key in d and not 0 <= float(d[key]) <= 1:
            raise ValidationError(f"{key} must be between 0 and 1")
    if "after_fetch_action" in d and d["after_fetch_action"] not in ("none", "mark_read", "delete"):
        raise ValidationError("after_fetch_action must be none | mark_read | delete")
    for key in ("mailboxes", "sender_filter", "subject_filter"):
        if key in d and not isinstance(d[key], list):
            raise ValidationError(f"{key} must be a list")
    return jsonify(get_db().settings.update(d))


@system_bp.get("/health")
def health():
    import requests
    db = get_db()
    try:
        tags = requests.get(f"{config.OLLAMA_HOST}/api/tags", timeout=3).json()
        models = [m["name"] for m in tags.get("models", [])]
        ollama = {"ok": True, "models": models,
                  "model_available": db.settings.get()["llm_model"] in models}
    except Exception as e:
        ollama = {"ok": False, "error": str(e)}
    return jsonify({"status": "ok", "ollama": ollama,
                    "graph_configured": bool(config.GRAPH_TENANT_ID and config.GRAPH_CLIENT_ID and config.GRAPH_CLIENT_SECRET),
                    "counts": {"categories": db.categories.count(), "forms": db.forms.count(),
                               "emails": db.emails.count(), "tickets": db.tickets.count(),
                               "corrections": db.corrections.count()}})
