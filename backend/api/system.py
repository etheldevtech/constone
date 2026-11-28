"""
Settings, health, background jobs, evaluation and fine tune.

  GET       /api/health                   Ollama / Graph / data status
  GET       /api/settings
  PUT|PATCH /api/settings                 change some settings (see config.DEFAULT_SETTINGS)
  GET       /api/jobs                     background jobs
  GET       /api/jobs/<id>                one job: status, progress log, result

  POST      /api/evaluation/run           {methods, limit, ids, tags} -> background job
  GET       /api/evaluation/reports       saved reports, newest first
  GET       /api/evaluation/reports/<id>  one report (?format=markdown)
  GET       /api/evaluation/dataset       the labelled emails

  GET       /api/finetune/stats           review statistics
  GET       /api/finetune/examples        verified examples (?category_id=)
  POST      /api/finetune/threshold       {report_id, target_accuracy, apply} -> best threshold
  POST      /api/finetune/export          reviews as chat JSONL in data/finetune/training.jsonl
"""

import requests
from flask import Blueprint, Response, jsonify, request

from backend import config, evaluation
from backend.ai import feedback
from backend.api.helpers import JOBS, json_body, start_job
from backend.db import NotFoundError, get_db
from backend.schemas import BadRequestError

bp = Blueprint("system", __name__, url_prefix="/api")


# Health and settings
@bp.get("/health")
def health():
    db = get_db()
    try:
        tags = requests.get(f"{config.OLLAMA_HOST}/api/tags", timeout=3).json()
        models = [m["name"] for m in tags.get("models", [])]
        ollama = {"ok": True, "models": models, "model_available": db.settings.get()["llm_model"] in models}
    except Exception as e:
        ollama = {"ok": False, "error": str(e)}
    counts = {name: len(getattr(db, name).all()) for name in ("categories", "forms", "emails", "tickets", "corrections")}
    return jsonify({"status": "ok", "ollama": ollama, "graph_configured": config.GRAPH_CONFIGURED, "counts": counts})


@bp.get("/settings")
def get_settings():
    return jsonify(get_db().settings.get())


@bp.route("/settings", methods=["PUT", "PATCH"])
def update_settings():
    d = json_body()
    unknown = set(d) - set(config.DEFAULT_SETTINGS)
    if unknown:
        raise BadRequestError(f"unknown settings: {sorted(unknown)}")
    for key in ("confidence_threshold", "similarity_threshold"):
        if key in d and not 0 <= float(d[key]) <= 1:
            raise BadRequestError(f"{key} must be between 0 and 1")
    if "after_fetch_action" in d and d["after_fetch_action"] not in ("none", "mark_read", "delete"):
        raise BadRequestError("after_fetch_action must be none | mark_read | delete")
    for key in ("mailboxes", "sender_filter", "subject_filter"):
        if key in d and not isinstance(d[key], list):
            raise BadRequestError(f"{key} must be a list")
    return jsonify(get_db().settings.update(d))


# Background jobs
@bp.get("/jobs")
def list_jobs():
    return jsonify([{k: v for k, v in job.items() if k not in ("result", "log")} for job in JOBS.values()])


@bp.get("/jobs/<job_id>")
def get_job(job_id):
    if job_id not in JOBS:
        raise NotFoundError(job_id)
    return jsonify(JOBS[job_id])


# Evaluation
@bp.post("/evaluation/run")
def run_evaluation():
    d = json_body()

    def work(log):
        report = evaluation.run(methods=d.get("methods"), limit=d.get("limit"), ids=d.get("ids"),
                                tags=d.get("tags"), progress=log)
        return {"report_id": report["id"], "summary": report["summary"]}

    return jsonify(start_job("evaluation", work)), 202


@bp.get("/evaluation/reports")
def list_reports():
    return jsonify(evaluation.list_reports())


@bp.get("/evaluation/reports/<report_id>")
def get_report(report_id):
    try:
        report = evaluation.load_report(report_id)
    except FileNotFoundError:
        raise NotFoundError(report_id)
    if request.args.get("format") == "markdown":
        return Response(evaluation.to_markdown(report), mimetype="text/markdown")
    return jsonify(report)


@bp.get("/evaluation/dataset")
def dataset():
    return jsonify(evaluation.load_dataset())


# Fine tune
@bp.get("/finetune/stats")
def finetune_stats():
    return jsonify(feedback.review_stats())


@bp.get("/finetune/examples")
def finetune_examples():
    return jsonify(feedback.verified_examples(request.args.get("category_id")))


@bp.post("/finetune/threshold")
def finetune_threshold():
    d = json_body()
    report_id = d.get("report_id") or next((r["id"] for r in evaluation.list_reports()), None)
    if not report_id:
        raise BadRequestError("no evaluation report found; run an evaluation with method 'ai' first")
    return jsonify(feedback.tune_threshold(evaluation.load_report(report_id),
                                           target_accuracy=float(d.get("target_accuracy", 0.95)),
                                           apply=bool(d.get("apply", False))))


@bp.post("/finetune/export")
def finetune_export():
    return jsonify(feedback.export_training_jsonl(config.DATA_DIR / "finetune" / "training.jsonl"))
