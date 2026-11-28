"""
common.py
Shared API helpers: error handling, request parsing and simple background jobs
(long tasks such as an evaluation run or a mailbox fetch).
"""

from __future__ import annotations

import threading
import traceback
import uuid
from typing import Any, Callable

import pydantic
from flask import Blueprint, Flask, jsonify, request

from backend.services.form_service import ValidationError
from backend.services.llm import LLMError
from backend.storage.json_store import NotFoundError, now_iso


def body() -> dict:
    data = request.get_json(silent=True)
    if data is None:
        if request.data:
            raise ValidationError("request body must be valid JSON")
        return {}
    if not isinstance(data, dict):
        raise ValidationError("request body must be a JSON object")
    return data


def arg_bool(name: str, default: bool | None = None) -> bool | None:
    v = request.args.get(name)
    if v is None:
        return default
    return v.lower() in ("1", "true", "yes", "y")


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(NotFoundError)
    def _404(e):
        return jsonify(error="not_found", message=f"'{e.args[0]}' was not found"), 404

    @app.errorhandler(ValidationError)
    def _400(e):
        return jsonify(error="validation_error", message=str(e)), 400

    @app.errorhandler(pydantic.ValidationError)
    def _422(e):
        details = [{"field": ".".join(map(str, err["loc"])), "message": err["msg"]} for err in e.errors()]
        return jsonify(error="invalid_input", details=details), 422

    @app.errorhandler(LLMError)
    def _503(e):
        return jsonify(error="llm_unavailable", message=str(e)), 503

    @app.errorhandler(404)
    def _route404(e):
        return jsonify(error="not_found", message="route not found"), 404

    @app.errorhandler(405)
    def _405(e):
        return jsonify(error="method_not_allowed", message=str(e)), 405

    @app.errorhandler(Exception)
    def _500(e):
        from werkzeug.exceptions import HTTPException

        from backend.services.graph_client import GraphError
        if isinstance(e, HTTPException):
            return jsonify(error=e.name.lower().replace(" ", "_"), message=e.description), e.code
        if isinstance(e, GraphError):
            return jsonify(error="graph_error", message=str(e)), 502
        if isinstance(e, ValueError):
            return jsonify(error="bad_request", message=str(e)), 400
        traceback.print_exc()
        return jsonify(error="internal_error", message=f"{type(e).__name__}: {e}"), 500


# Background jobs
_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def start_job(kind: str, fn: Callable[[Callable[[str], None]], Any]) -> dict:
    job_id = uuid.uuid4().hex[:12]
    job = {"id": job_id, "kind": kind, "status": "running", "started_at": now_iso(),
           "finished_at": None, "log": [], "result": None, "error": None}
    with _jobs_lock:
        _jobs[job_id] = job

    def log(msg: str) -> None:
        job["log"].append(msg)
        del job["log"][:-200]

    def runner():
        try:
            job["result"] = fn(log)
            job["status"] = "done"
        except Exception as e:
            traceback.print_exc()
            job["status"], job["error"] = "failed", f"{type(e).__name__}: {e}"
        job["finished_at"] = now_iso()

    threading.Thread(target=runner, daemon=True, name=f"job-{kind}-{job_id}").start()
    return job


def get_job(job_id: str) -> dict:
    if job_id not in _jobs:
        raise NotFoundError(job_id)
    return _jobs[job_id]


jobs_bp = Blueprint("jobs", __name__, url_prefix="/api/jobs")


@jobs_bp.get("")
def list_jobs():
    return jsonify([{k: v for k, v in j.items() if k not in ("result", "log")} for j in _jobs.values()])


@jobs_bp.get("/<job_id>")
def job_detail(job_id):
    return jsonify(get_job(job_id))
