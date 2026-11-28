"""
scheduler.py
Periodic job: fetch new mail from Graph, then run the AI on pending emails.
Failures are logged and retried on the next run (emails stay "pending" until
MAX_ATTEMPTS is reached).

    python -m backend.scheduler          # run forever
    python -m backend.scheduler --once   # one cycle (e.g. Windows Task Scheduler)
"""

from __future__ import annotations

import argparse
import logging
import threading
import time

from backend.services import email_service
from backend.storage.db import get_db

log = logging.getLogger("scheduler")
_stop = threading.Event()


def run_once() -> dict:
    settings = get_db().settings.get()
    result: dict = {"fetch": None, "process": None}
    if settings.get("mailboxes"):
        try:
            f = email_service.fetch_from_graph()
            result["fetch"] = {"stored": len(f["stored"]), "duplicates": f["duplicates"], "filtered": f["filtered"]}
            log.info("fetch: %s", result["fetch"])
        except Exception as e:
            log.error("fetch failed: %s", e)
            result["fetch"] = {"error": str(e)}
    else:
        log.info("no mailbox configured - skipping fetch")
    if settings.get("auto_process", True):
        p = email_service.process_pending(limit=50)
        result["process"] = {"processed": len(p["processed"]), "failed": len(p["failed"])}
        if p["processed"] or p["failed"]:
            log.info("process: %s", result["process"])
    return result


def loop() -> None:
    while not _stop.is_set():
        started = time.time()
        try:
            run_once()
        except Exception:
            log.exception("scheduler cycle failed")
        minutes = float(get_db().settings.get().get("fetch_interval_minutes", 5))
        _stop.wait(max(10.0, minutes * 60 - (time.time() - started)))


def start_in_background() -> threading.Thread:
    t = threading.Thread(target=loop, daemon=True, name="scheduler")
    t.start()
    log.info("scheduler started")
    return t


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    if ap.parse_args().once:
        print(run_once())
    else:
        try:
            loop()
        except KeyboardInterrupt:
            _stop.set()
