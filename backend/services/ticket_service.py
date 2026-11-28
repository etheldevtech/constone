"""
ticket_service.py  (Week 5-6: Ticket Resource - CRUD + update status)
"""

from __future__ import annotations

from typing import Any

from backend.models import (STATUS_TRANSITIONS, ReviewIn, StatusUpdate, TicketIn,
                            TicketUpdate)
from backend.services.form_parser import normalise_value
from backend.services.form_service import ValidationError
from backend.storage.db import get_db
from backend.storage.json_store import now_iso


# helpers
def _history(status: str, by: str, note: str = "", from_status: str | None = None) -> dict:
    return {"from": from_status, "to": status, "by": by, "note": note, "at": now_iso()}


def _validate_fields(category: dict, fields: dict[str, Any]) -> tuple[dict, list[str]]:
    """Normalise submitted field values against the category's form."""
    if not category.get("form_id"):
        return dict(fields or {}), []
    form = get_db().forms.get(category["form_id"])
    known = {f["name"]: f for f in form["fields"]}
    unknown = [k for k in (fields or {}) if k not in known]
    if unknown:
        raise ValidationError(f"unknown field(s) for form '{form['name']}': {unknown}")
    out, issues = {}, []
    for name, f in known.items():
        value, issue = normalise_value(fields.get(name), f) if name in (fields or {}) else (None, None)
        out[name] = value
        if issue:
            issues.append(issue)
    return out, issues


def _missing_required(category: dict, values: dict) -> list[str]:
    if not category.get("form_id"):
        return []
    form = get_db().forms.get(category["form_id"])
    return [f["name"] for f in form["fields"] if f.get("required") and values.get(f["name"]) in (None, "", [])]


# Read
def list_tickets(status: str | None = None, category_id: str | None = None,
                 needs_review: bool | None = None, q: str | None = None,
                 assigned_team: str | None = None, include_deleted: bool = False,
                 sort: str = "-created_at", page: int = 1, page_size: int = 50) -> dict:
    items = get_db().tickets.all(include_deleted=include_deleted)
    if status:
        wanted = {s.strip().lower() for s in status.split(",")}
        items = [t for t in items if t["status"].lower() in wanted]
    if category_id:
        items = [t for t in items if t.get("category_id") == category_id]
    if assigned_team:
        items = [t for t in items if (t.get("assigned_team") or "").lower() == assigned_team.lower()]
    if needs_review is not None:
        items = [t for t in items if (t["status"] == "Needs Review") == needs_review]
    if q:
        ql = q.lower()
        items = [t for t in items if ql in (t.get("subject", "") + " " + t.get("description", "") + " "
                                            + t.get("requester", {}).get("email", "")).lower()
                 or ql in t["id"].lower()]
    key = sort.lstrip("-")
    items.sort(key=lambda t: (t.get(key) is None, str(t.get(key, ""))), reverse=sort.startswith("-"))
    total = len(items)
    start = (max(page, 1) - 1) * page_size
    return {"total": total, "page": page, "page_size": page_size, "items": items[start:start + page_size]}


def get_ticket(ticket_id: str, include_deleted: bool = False) -> dict:
    return get_db().tickets.get(ticket_id, include_deleted=include_deleted)


# Create
def create_ticket(data: dict) -> dict:
    """Manual creation by staff."""
    t = TicketIn.model_validate(data)
    db = get_db()
    category = db.categories.get(t.category_id)
    fields, issues = _validate_fields(category, t.fields)
    ticket = {
        "source": "manual",
        "email_id": None,
        "subject": t.subject,
        "description": t.description,
        "requester": t.requester.model_dump(),
        "category_id": category["id"],
        "category_name": category["name"],
        "form_id": category.get("form_id"),
        "fields": fields,
        "field_issues": issues,
        "missing_required": _missing_required(category, fields),
        "priority": (t.priority.value if t.priority else category.get("default_priority", "Normal")),
        "assigned_team": t.assigned_team if t.assigned_team is not None else category.get("assigned_team", ""),
        "assigned_to": t.assigned_to,
        "status": "New",
        "status_history": [_history("New", t.created_by, "created manually")],
        "ai": None,
        "reviewed": True,
        "created_by": t.created_by,
    }
    return db.tickets.insert(ticket)


def create_ticket_from_analysis(email: dict, analysis: dict) -> dict:
    """Called by the pipeline after the AI analysed an email."""
    db = get_db()
    existing = db.tickets.find_one(email_id=email["id"])
    if existing:
        return existing                                     # never create twice
    category = db.categories.get(analysis["category_id"]) if analysis.get("category_id") else None
    status = "Needs Review" if analysis.get("needs_review") or not category else "New"
    ai = {k: analysis.get(k) for k in (
        "category_id", "category", "confidence", "reason", "needs_review", "review_reasons",
        "language", "keyword_hints", "fields", "field_issues", "missing_required",
        "field_disagreements", "model", "llm_calls", "processing_seconds", "agents", "form_version")}
    ticket = {
        "source": "email",
        "email_id": email["id"],
        "mailbox": email.get("mailbox"),
        "subject": email.get("subject", ""),
        "description": analysis.get("cleaned_email", {}).get("body", email.get("body", ""))[:4000],
        "requester": {"name": email.get("sender_name", ""), "email": email.get("sender_email", "")},
        "category_id": category["id"] if category else None,
        "category_name": category["name"] if category else None,
        "form_id": analysis.get("form_id"),
        "fields": analysis.get("fields", {}),
        "field_issues": analysis.get("field_issues", []),
        "missing_required": analysis.get("missing_required", []),
        "priority": analysis.get("suggested_priority") or (category or {}).get("default_priority", "Normal"),
        "assigned_team": (category or {}).get("assigned_team", ""),
        "assigned_to": None,
        "status": status,
        "status_history": [_history(status, "ai", "; ".join(analysis.get("review_reasons", [])) or
                                    f"auto-created ({analysis.get('confidence', 0):.2f})")],
        "ai": ai,
        "reviewed": False,
        "created_by": "ai",
    }
    return db.tickets.insert(ticket)


# Update
def update_ticket(ticket_id: str, data: dict) -> dict:
    u = TicketUpdate.model_validate(data)
    db = get_db()
    ticket = db.tickets.get(ticket_id)
    if ticket["status"] in ("Closed", "Rejected"):
        raise ValidationError(f"ticket is {ticket['status']}; reopen it before editing")
    patch: dict[str, Any] = {}
    for key in ("subject", "description", "assigned_team", "assigned_to"):
        if getattr(u, key) is not None:
            patch[key] = getattr(u, key)
    if u.priority is not None:
        patch["priority"] = u.priority.value
    if u.fields is not None:
        category = db.categories.get(ticket["category_id"])
        merged = {**ticket.get("fields", {}), **u.fields}
        patch["fields"], patch["field_issues"] = _validate_fields(category, merged)
        patch["missing_required"] = _missing_required(category, patch["fields"])
    patch["updated_by"] = u.updated_by
    return db.tickets.update(ticket_id, patch)


def update_status(ticket_id: str, data: dict) -> dict:
    s = StatusUpdate.model_validate(data)
    db = get_db()
    ticket = db.tickets.get(ticket_id)
    current, new = ticket["status"], s.status.value
    if new == current:
        return ticket
    allowed = STATUS_TRANSITIONS.get(current, set())
    if new not in allowed:
        raise ValidationError(f"cannot change status from '{current}' to '{new}'. "
                              f"Allowed: {sorted(allowed)}")
    if current == "Needs Review" and new in ("New", "Assigned") and not ticket.get("category_id"):
        raise ValidationError("choose a category (POST /review) before accepting this ticket")
    history = ticket.get("status_history", []) + [_history(new, s.by, s.note, current)]
    patch = {"status": new, "status_history": history}
    if new == "Resolved":
        patch["resolved_at"] = now_iso()
    if new == "Closed":
        patch["closed_at"] = now_iso()
    return db.tickets.update(ticket_id, patch)


def review_ticket(ticket_id: str, data: dict) -> dict:
    """
    Human-in-the-loop: staff approve the AI result or correct category / fields.
    The decision is stored in corrections.json and becomes a verified example (fine tune).
    """
    r = ReviewIn.model_validate(data)
    db = get_db()
    ticket = db.tickets.get(ticket_id)
    ai = ticket.get("ai") or {}

    category_id = r.category_id or ticket.get("category_id")
    if not category_id:
        raise ValidationError("this ticket has no category; send category_id to correct it")
    category = db.categories.get(category_id)
    category_changed = category_id != ai.get("category_id")

    if category_changed:
        base = {}                                   # old fields belong to another form
    else:
        base = dict(ticket.get("fields", {}))
    if r.fields:
        base.update(r.fields)
    fields, issues = _validate_fields(category, base)

    ai_fields = ai.get("fields") or {}
    if category_changed:
        changed = sorted(k for k, v in fields.items() if v is not None)
    else:
        changed = sorted(k for k in set(fields) | set(ai_fields)
                         if (fields.get(k) or None) != (ai_fields.get(k) or None))
    # what really happened decides the action (an "approve" with edits is a correction)
    action = "correct" if (category_changed or changed) else "approve"

    email_text = ""
    if ticket.get("email_id"):
        try:
            email = db.emails.get(ticket["email_id"])
            email_text = f"Subject: {email.get('subject', '')}\n\n{email.get('clean_body') or email.get('body', '')}"
        except KeyError:
            pass
    email_text = email_text or f"Subject: {ticket.get('subject', '')}\n\n{ticket.get('description', '')}"

    db.corrections.insert({
        "ticket_id": ticket_id,
        "email_id": ticket.get("email_id"),
        "email_text": email_text[:4000],
        "action": action,
        "ai_category_id": ai.get("category_id"),
        "ai_category": ai.get("category"),
        "ai_confidence": ai.get("confidence"),
        "final_category_id": category["id"],
        "final_category": category["name"],
        "form_id": category.get("form_id"),
        "ai_fields": ai_fields,
        "final_fields": fields,
        "changed_fields": changed,
        "category_changed": category_changed,
        "use_as_example": r.add_as_example,
        "by": r.by,
        "note": r.note,
    })

    new_status = "New" if ticket["status"] in ("Needs Review", "Rejected") else ticket["status"]
    history = ticket.get("status_history", [])
    if new_status != ticket["status"]:
        history = history + [_history(new_status, r.by, f"review: {action}. {r.note}".strip(), ticket["status"])]
    patch = {
        "category_id": category["id"],
        "category_name": category["name"],
        "form_id": category.get("form_id"),
        "fields": fields,
        "field_issues": issues,
        "missing_required": _missing_required(category, fields),
        "status": new_status,
        "status_history": history,
        "reviewed": True,
        "review": {"action": action, "by": r.by, "at": now_iso(), "changed_fields": changed,
                   "category_changed": category_changed},
    }
    if category_changed:
        patch["assigned_team"] = category.get("assigned_team", "")
    return db.tickets.update(ticket_id, patch)


# Delete (soft)
def delete_ticket(ticket_id: str, by: str = "staff") -> dict:
    db = get_db()
    db.tickets.get(ticket_id)
    db.tickets.update(ticket_id, {"deleted_by": by})
    return db.tickets.delete(ticket_id, soft=True)


def restore_ticket(ticket_id: str) -> dict:
    return get_db().tickets.restore(ticket_id)


def ticket_summary() -> dict:
    items = get_db().tickets.all()
    by_status: dict[str, int] = {}
    by_category: dict[str, int] = {}
    for t in items:
        by_status[t["status"]] = by_status.get(t["status"], 0) + 1
        key = t.get("category_name") or "(none)"
        by_category[key] = by_category.get(key, 0) + 1
    return {"total": len(items), "by_status": by_status, "by_category": by_category}
