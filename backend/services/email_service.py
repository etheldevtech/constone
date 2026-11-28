"""
email_service.py
Email retrieval (Graph / .eml / manual), de-duplication, and processing
(email -> AI analyst -> ticket). No email is stored or processed twice.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime

from backend.models import EmailIn
from backend.services.analyst import EmailAnalyst, analyze_email_record
from backend.services.email_cleaner import clean_email
from backend.services.ticket_service import create_ticket_from_analysis
from backend.storage.db import get_db
from backend.storage.json_store import now_iso

log = logging.getLogger("email_service")
MAX_ATTEMPTS = 3


# Store
def _is_duplicate(record: dict) -> dict | None:
    db = get_db()
    for key in ("graph_id", "internet_message_id"):
        if record.get(key):
            found = db.emails.find(include_deleted=True, **{key: record[key]})
            if found:
                return found[0]
    return None


def store_email(record: dict) -> tuple[dict, bool]:
    """Returns (email, created). Duplicates are not stored again."""
    dup = _is_duplicate(record)
    if dup:
        return dup, False
    cleaned = clean_email(record.get("subject", ""), record.get("body", ""))
    record = {**record, "clean_body": cleaned["body"], "language": cleaned["language"],
              "status": "pending", "attempts": 0, "error": None, "ticket_id": None}
    return get_db().emails.insert(record), True


def passes_filters(record: dict, settings: dict) -> tuple[bool, str]:
    # each entry is a full address ("a@b.com") or a domain ("@b.com" / "b.com")
    senders = [s.lower().strip() for s in settings.get("sender_filter") or [] if s.strip()]
    sender = (record.get("sender_email") or "").lower()

    def sender_ok(rule: str) -> bool:
        if "@" in rule.lstrip("@"):
            return sender == rule
        return sender.endswith("@" + rule.lstrip("@"))

    if senders and not any(sender_ok(s) for s in senders):
        return False, "sender not in sender_filter"
    subjects = [s.lower() for s in settings.get("subject_filter") or []]
    if subjects and not any(s in (record.get("subject") or "").lower() for s in subjects):
        return False, "subject does not match subject_filter"
    return True, ""


# Graph fetch
def fetch_from_graph(mailboxes: list[str] | None = None, since_iso: str | None = None,
                     dry_run: bool = False, client=None) -> dict:
    from backend.services.graph_client import GraphClient, message_to_record

    db = get_db()
    settings = db.settings.get()
    mailboxes = mailboxes or settings.get("mailboxes") or []
    if not mailboxes:
        raise ValueError("no mailbox configured (settings.mailboxes)")
    client = client or GraphClient()
    action = "none" if dry_run else settings.get("after_fetch_action", "mark_read")
    summary = {"mailboxes": {}, "stored": [], "duplicates": 0, "filtered": 0, "dry_run": dry_run}
    last_fetch = dict(settings.get("last_fetch_at") or {})

    for mb in mailboxes:
        since = since_iso or last_fetch.get(mb) or (
            datetime.now(timezone.utc) - timedelta(minutes=int(settings.get("initial_lookback_minutes", 1440)))
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        seen = stored = 0
        newest = since
        for msg in client.list_messages(mb, since_iso=since, only_unread=settings.get("only_unread", True)):
            seen += 1
            record = message_to_record(msg, mb)
            newest = max(newest, record["received_at"] or newest)
            ok, why = passes_filters(record, settings)
            if not ok:
                summary["filtered"] += 1
                continue
            if dry_run:
                summary["stored"].append({"subject": record["subject"], "from": record["sender_email"],
                                          "received_at": record["received_at"], "dry_run": True})
                continue
            if record["has_attachments"]:
                try:
                    record["attachments"] = client.attachment_names(mb, record["graph_id"])
                except Exception as e:  # attachments are optional context
                    log.warning("attachment list failed: %s", e)
            email, created = store_email(record)
            if not created:
                summary["duplicates"] += 1
            else:
                stored += 1
                summary["stored"].append({"id": email["id"], "subject": email["subject"]})
            # only touch the mailbox after the email is safely stored
            try:
                if action == "mark_read":
                    client.mark_read(mb, record["graph_id"])
                elif action == "delete":
                    client.delete_message(mb, record["graph_id"])
            except Exception as e:
                log.warning("after-fetch action '%s' failed for %s: %s", action, record["graph_id"], e)
        summary["mailboxes"][mb] = {"since": since, "seen": seen, "stored": stored}
        if not dry_run:
            last_fetch[mb] = newest
    if not dry_run:
        db.settings.update({"last_fetch_at": last_fetch})
    return summary


# Other sources
def import_eml(raw: bytes, mailbox: str = "eml-import") -> tuple[dict, bool]:
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    part = msg.get_body(preferencelist=("plain", "html"))
    body = part.get_content() if part else ""
    name, addr = parseaddr(msg.get("From", ""))
    try:
        received = parsedate_to_datetime(msg.get("Date")).astimezone(timezone.utc).isoformat()
    except Exception:
        received = now_iso()
    attachments = [p.get_filename() for p in msg.iter_attachments() if p.get_filename()]
    record = {
        "source": "eml", "mailbox": mailbox, "graph_id": None,
        "internet_message_id": (msg.get("Message-ID") or "").strip() or None,
        "conversation_id": None,
        "subject": str(msg.get("Subject", "")).strip(),
        "sender_name": name, "sender_email": addr.lower(),
        "to": [a.strip() for a in str(msg.get("To", "")).split(",") if a.strip()],
        "cc": [], "received_at": received, "body": body,
        "has_attachments": bool(attachments), "attachments": attachments,
    }
    return store_email(record)


def create_email(data: dict) -> tuple[dict, bool]:
    e = EmailIn.model_validate(data)
    record = {"source": "manual", "mailbox": e.mailbox, "graph_id": None, "internet_message_id": None,
              "conversation_id": None, "subject": e.subject, "sender_name": e.sender_name,
              "sender_email": e.sender_email.lower(), "to": [], "cc": [],
              "received_at": e.received_at or now_iso(), "body": e.body,
              "has_attachments": False, "attachments": []}
    return store_email(record)


# Processing
def process_email(email_id: str, analyst: EmailAnalyst | None = None, force: bool = False) -> dict:
    """Run the AI on one email and create the ticket. Returns {"email", "ticket", "analysis"}."""
    db = get_db()
    email = db.emails.get(email_id)
    if email.get("ticket_id") and not force:
        return {"email": email, "ticket": db.tickets.get(email["ticket_id"]), "analysis": None,
                "message": "already processed"}
    db.emails.update(email_id, {"status": "processing", "attempts": email.get("attempts", 0) + 1})
    try:
        analysis = analyze_email_record(email, analyst)
        ticket = create_ticket_from_analysis(email, analysis)
        email = db.emails.update(email_id, {"status": "processed", "ticket_id": ticket["id"],
                                            "processed_at": now_iso(), "error": None})
        return {"email": email, "ticket": ticket, "analysis": analysis}
    except Exception as e:
        log.exception("processing %s failed", email_id)
        attempts = db.emails.get(email_id).get("attempts", 1)
        status = "failed" if attempts >= MAX_ATTEMPTS else "pending"   # pending -> retried later
        db.emails.update(email_id, {"status": status, "error": f"{type(e).__name__}: {e}"})
        raise


def process_pending(limit: int = 20, analyst: EmailAnalyst | None = None) -> dict:
    db = get_db()
    pending = [e for e in db.emails.all() if e.get("status") == "pending"][:limit]
    analyst = analyst or (EmailAnalyst() if pending else None)
    done, failed = [], []
    for e in pending:
        try:
            r = process_email(e["id"], analyst)
            done.append({"email_id": e["id"], "ticket_id": r["ticket"]["id"],
                         "status": r["ticket"]["status"], "category": r["ticket"].get("category_name")})
        except Exception as ex:
            failed.append({"email_id": e["id"], "error": str(ex)})
    return {"processed": done, "failed": failed}


def purge_email(email_id: str) -> dict:
    """Privacy: remove the personal content of an email but keep the audit record."""
    return get_db().emails.update(email_id, {
        "body": "", "unique_body": "", "clean_body": "", "sender_name": "", "sender_email": "",
        "to": [], "cc": [], "attachments": [], "purged_at": now_iso()}, include_deleted=True)
