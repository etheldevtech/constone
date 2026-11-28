"""
Shared by the route modules: reading the request, and background jobs.

A background job runs a long task (an evaluation, a mailbox fetch) in a
thread. The client gets the job at once (HTTP 202) and follows it with
GET /api/jobs/<id>. Jobs live in memory, so a restart forgets them.
"""

from __future__ import annotations

import threading
import traceback
import uuid
from typing import Any, Callable

from flask import request

from backend.db import now_iso
from backend.schemas import BadRequestError


def json_body() -> dict:
    """The request's JSON object; {} when there is no body."""
    data = request.get_json(silent=True)
    if data is None:
        if request.data:
            raise BadRequestError("request body must be valid JSON")
        return {}
    if not isinstance(data, dict):
        raise BadRequestError("request body must be a JSON object")
    return data


def flag(name: str, default: bool | None = None) -> bool | None:
    """A yes/no query parameter: ?process=true (also 1, yes, y)."""
    value = request.args.get(name)
    return default if value is None else value.lower() in ("1", "true", "yes", "y")


JOBS: dict[str, dict] = {}


def start_job(kind: str, work: Callable[[Callable[[str], None]], Any]) -> dict:
    """Run work(log) in a thread. log(message) adds a progress line to the job."""
    job = {"id": uuid.uuid4().hex[:12], "kind": kind, "status": "running", "started_at": now_iso(),
           "finished_at": None, "log": [], "result": None, "error": None}
    JOBS[job["id"]] = job

    def log(message: str) -> None:
        job["log"].append(message)
        del job["log"][:-200]                    # keep the last 200 lines

    def run():
        try:
            job["result"] = work(log)
            job["status"] = "done"
        except Exception as e:
            traceback.print_exc()
            job["status"], job["error"] = "failed", f"{type(e).__name__}: {e}"
        job["finished_at"] = now_iso()

    threading.Thread(target=run, daemon=True, name=f"job-{kind}-{job['id']}").start()
    return job
