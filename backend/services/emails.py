"""
Email intake: bring emails in, store each one once, turn them into tickets.

Sources      Microsoft Graph (fetch_from_graph), an .eml file (import_eml),
             or the API (create_email).
Duplicates   An email whose graph_id or Message-ID is already stored is skipped.
Processing   process_email() runs the AI analyst and creates the ticket. On an
             error the email goes back to "pending" and is retried, at most 3 times.
Scheduler    run_cycle() = fetch + process. start_scheduler() repeats it every
             settings.fetch_interval_minutes.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime

from backend.ai.analyst import EmailAnalyst
from backend.ai.email_text import clean_email
from backend.db import get_db, now_iso
from backend.schemas import EmailIn
from backend.services.graph import GraphClient
from backend.services.tickets import create_ticket_from_analysis

log = logging.getLogger("emails")
MAX_ATTEMPTS = 3


# Storing
def store_email(record: dict) -> tuple[dict, bool]:
    """Save an email record. Returns (email, created); a duplicate returns the stored one."""
    db = get_db()
    for key in ("graph_id", "internet_message_id"):
        if record.get(key):
            found = db.emails.find(include_deleted=True, **{key: record[key]})
            if found:
                return found[0], False
    cleaned = clean_email(record.get("subject", ""), record.get("body", ""))
    return db.emails.insert({**record, "clean_body": cleaned["body"], "language": cleaned["language"],
                             "status": "pending", "attempts": 0, "error": None, "ticket_id": None}), True


def _passes_filters(record: dict, settings: dict) -> bool:
    """settings.sender_filter: full addresses ("a@b.com") or domains ("@b.com" / "b.com").
    settings.subject_filter: words the subject must contain. An empty list lets everything in."""
    sender = (record.get("sender_email") or "").lower()
    senders = [s.lower().strip() for s in settings.get("sender_filter") or [] if s.strip()]
    if senders and not any(sender == s if "@" in s.lstrip("@") else sender.endswith("@" + s.lstrip("@"))
                           for s in senders):
        return False
    subjects = [s.lower() for s in settings.get("subject_filter") or []]
    return not subjects or any(s in (record.get("subject") or "").lower() for s in subjects)


# Sources
def fetch_from_graph(mailboxes: list[str] | None = None, since_iso: str | None = None,
                     dry_run: bool = False, client=None) -> dict:
    """
    Read new Inbox mail of each mailbox and store it. Without `since`, a mailbox
    is read from its last_fetch_at (first time: initial_lookback_minutes ago).
    The mailbox is only changed (mark read / delete) after the email is stored.
    dry_run lists the mail without storing or changing anything.
    """
    db = get_db()
    settings = db.settings.get()
    mailboxes = mailboxes or settings.get("mailboxes") or []
    if not mailboxes:
        raise ValueError("no mailbox configured (settings.mailboxes)")
    client = client or GraphClient()
    action = "none" if dry_run else settings.get("after_fetch_action", "mark_read")
    last_fetch = dict(settings.get("last_fetch_at") or {})
    summary = {"mailboxes": {}, "stored": [], "duplicates": 0, "filtered": 0, "dry_run": dry_run}

    for mailbox in mailboxes:
        lookback = timedelta(minutes=int(settings.get("initial_lookback_minutes", 1440)))
        since = since_iso or last_fetch.get(mailbox) or \
            (datetime.now(timezone.utc) - lookback).strftime("%Y-%m-%dT%H:%M:%SZ")
        seen = stored = 0
        newest = since
        for record in client.list_messages(mailbox, since_iso=since, only_unread=settings.get("only_unread", True)):
            seen += 1
            newest = max(newest, record["received_at"] or newest)
            if not _passes_filters(record, settings):
                summary["filtered"] += 1
                continue
            if dry_run:
                summary["stored"].append({"subject": record["subject"], "from": record["sender_email"],
                                          "received_at": record["received_at"], "dry_run": True})
                continue
            if record["has_attachments"]:
                try:
                    record["attachments"] = client.attachment_names(mailbox, record["graph_id"])
                except Exception as e:                 # attachment names are only extra context
                    log.warning("attachment list failed: %s", e)
            email, created = store_email(record)
            if created:
                stored += 1
                summary["stored"].append({"id": email["id"], "subject": email["subject"]})
            else:
                summary["duplicates"] += 1
            try:
                if action == "mark_read":
                    client.mark_read(mailbox, record["graph_id"])
                elif action == "delete":
                    client.delete_message(mailbox, record["graph_id"])
            except Exception as e:
                log.warning("after-fetch action '%s' failed for %s: %s", action, record["graph_id"], e)
        summary["mailboxes"][mailbox] = {"since": since, "seen": seen, "stored": stored}
        last_fetch[mailbox] = newest
    if not dry_run:
        db.settings.update({"last_fetch_at": last_fetch})
    return summary


def import_eml(raw: bytes, mailbox: str = "eml-import") -> tuple[dict, bool]:
    """Store an email saved as an .eml file."""
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    part = msg.get_body(preferencelist=("plain", "html"))
    name, address = parseaddr(msg.get("From", ""))
    try:
        received = parsedate_to_datetime(msg.get("Date")).astimezone(timezone.utc).isoformat()
    except Exception:
        received = now_iso()
    attachments = [p.get_filename() for p in msg.iter_attachments() if p.get_filename()]
    return store_email({
        "source": "eml", "mailbox": mailbox, "graph_id": None,
        "internet_message_id": (msg.get("Message-ID") or "").strip() or None,
        "conversation_id": None,
        "subject": str(msg.get("Subject", "")).strip(),
        "sender_name": name, "sender_email": address.lower(),
        "to": [a.strip() for a in str(msg.get("To", "")).split(",") if a.strip()],
        "cc": [], "received_at": received, "body": part.get_content() if part else "",
        "has_attachments": bool(attachments), "attachments": attachments,
    })


def create_email(data: dict) -> tuple[dict, bool]:
    """Store an email sent to the API as JSON."""
    e = EmailIn.model_validate(data)
    return store_email({
        "source": "manual", "mailbox": e.mailbox, "graph_id": None, "internet_message_id": None,
        "conversation_id": None, "subject": e.subject, "sender_name": e.sender_name,
        "sender_email": e.sender_email.lower(), "to": [], "cc": [],
        "received_at": e.received_at or now_iso(), "body": e.body,
        "has_attachments": False, "attachments": [],
    })


def delete_email(email_id: str, purge: bool = False) -> dict:
    """Soft delete. purge=True also blanks the personal content but keeps the audit record."""
    db = get_db()
    if purge:
        db.emails.update(email_id, {
            "body": "", "unique_body": "", "clean_body": "", "sender_name": "", "sender_email": "",
            "to": [], "cc": [], "attachments": [], "purged_at": now_iso()}, include_deleted=True)
    return db.emails.delete(email_id)


# Processing
def process_email(email_id: str, analyst: EmailAnalyst | None = None, force: bool = False) -> dict:
    """Run the AI on one email and create its ticket. Returns {"email", "ticket", "analysis"}."""
    db = get_db()
    email = db.emails.get(email_id)
    if email.get("ticket_id") and not force:
        return {"email": email, "ticket": db.tickets.get(email["ticket_id"]), "analysis": None,
                "message": "already processed"}
    db.emails.update(email_id, {"status": "processing", "attempts": email.get("attempts", 0) + 1})
    try:
        analysis = (analyst or EmailAnalyst()).analyze(
            email.get("subject", ""), email.get("body", ""), email.get("sender_name", ""),
            email.get("sender_email", ""), email.get("received_at"))
        ticket = create_ticket_from_analysis(email, analysis)
        email = db.emails.update(email_id, {"status": "processed", "ticket_id": ticket["id"],
                                            "processed_at": now_iso(), "error": None})
        return {"email": email, "ticket": ticket, "analysis": analysis}
    except Exception as e:
        log.exception("processing %s failed", email_id)
        attempts = db.emails.get(email_id).get("attempts", 1)
        db.emails.update(email_id, {"status": "failed" if attempts >= MAX_ATTEMPTS else "pending",
                                    "error": f"{type(e).__name__}: {e}"})
        raise


def process_pending(limit: int = 20, analyst: EmailAnalyst | None = None) -> dict:
    pending = [e for e in get_db().emails.all() if e.get("status") == "pending"][:limit]
    analyst = analyst or (EmailAnalyst() if pending else None)
    done, failed = [], []
    for e in pending:
        try:
            ticket = process_email(e["id"], analyst)["ticket"]
            done.append({"email_id": e["id"], "ticket_id": ticket["id"], "status": ticket["status"],
                         "category": ticket.get("category_name")})
        except Exception as ex:
            failed.append({"email_id": e["id"], "error": str(ex)})
    return {"processed": done, "failed": failed}


# Scheduler
def run_cycle() -> dict:
    """One scheduler cycle: fetch from every configured mailbox, then run the AI on pending mail."""
    settings = get_db().settings.get()
    result: dict = {"fetch": None, "process": None}
    if settings.get("mailboxes"):
        try:
            f = fetch_from_graph()
            result["fetch"] = {"stored": len(f["stored"]), "duplicates": f["duplicates"], "filtered": f["filtered"]}
            log.info("fetch: %s", result["fetch"])
        except Exception as e:
            log.error("fetch failed: %s", e)
            result["fetch"] = {"error": str(e)}
    else:
        log.info("no mailbox configured - skipping fetch")
    if settings.get("auto_process", True):
        p = process_pending(limit=50)
        result["process"] = {"processed": len(p["processed"]), "failed": len(p["failed"])}
        if p["processed"] or p["failed"]:
            log.info("process: %s", result["process"])
    return result


def start_scheduler() -> threading.Thread:
    """Run run_cycle() every fetch_interval_minutes in a background thread."""
    def loop():
        while True:
            started = time.time()
            try:
                run_cycle()
            except Exception:
                log.exception("scheduler cycle failed")
            minutes = float(get_db().settings.get().get("fetch_interval_minutes", 5))
            time.sleep(max(10.0, minutes * 60 - (time.time() - started)))

    thread = threading.Thread(target=loop, daemon=True, name="scheduler")
    thread.start()
    log.info("scheduler started")
    return thread
