"""
Emails and the AI playground.

  GET    /api/emails                    list (?status=pending|processing|processed|failed)
  POST   /api/emails                    add an email {subject, body, sender_email, sender_name} (?process=true)
  POST   /api/emails/import             upload an .eml file: multipart field "file" or the raw body (?process=true)
  POST   /api/emails/fetch              fetch from Graph {mailboxes, since, dry_run, process, limit, background}
  POST   /api/emails/process-pending    run the AI on every pending email {limit, background}
  GET    /api/emails/<id>               one email, with its body
  POST   /api/emails/<id>/process       run the AI -> ticket (?force=true to run it again)
  DELETE /api/emails/<id>               soft delete (?purge=true also removes the personal content)

  POST   /api/analyze                   {subject, body, sender_name, sender_email} -> AI result, nothing saved
"""

from flask import Blueprint, jsonify, request

from backend.ai.analyst import EmailAnalyst
from backend.api.helpers import flag, json_body, start_job
from backend.db import get_db
from backend.schemas import BadRequestError
from backend.services import emails

bp = Blueprint("emails", __name__, url_prefix="/api")


def _summary(email: dict) -> dict:
    """An email without its (long) body."""
    return {k: email.get(k) for k in ("id", "source", "mailbox", "subject", "sender_name", "sender_email",
                                      "received_at", "language", "status", "attempts", "error", "ticket_id")}


@bp.get("/emails")
def list_emails():
    items = get_db().emails.all(include_deleted=flag("include_deleted", False))
    if request.args.get("status"):
        items = [e for e in items if e.get("status") == request.args["status"]]
    items.sort(key=lambda e: e.get("received_at") or "", reverse=True)
    return jsonify([_summary(e) for e in items])


@bp.post("/emails")
def create_email():
    email, created = emails.create_email(json_body())
    result = {"email": _summary(email), "created": created}
    if flag("process", False):
        result["ticket"] = emails.process_email(email["id"])["ticket"]
    return jsonify(result), 201 if created else 200


@bp.post("/emails/import")
def import_eml():
    upload = request.files.get("file")
    raw = upload.read() if upload else request.get_data()
    if not raw:
        raise BadRequestError("send an .eml file as multipart field 'file' or as the raw body")
    email, created = emails.import_eml(raw)
    result = {"email": _summary(email), "created": created}
    if flag("process", False):
        result["ticket"] = emails.process_email(email["id"])["ticket"]
    return jsonify(result), 201 if created else 200


@bp.post("/emails/fetch")
def fetch():
    data = json_body()

    def work(log):
        res = emails.fetch_from_graph(mailboxes=data.get("mailboxes"), since_iso=data.get("since"),
                                      dry_run=bool(data.get("dry_run", False)))
        log(f"fetched: {len(res['stored'])} new, {res['duplicates']} duplicates, {res['filtered']} filtered")
        if not data.get("dry_run") and data.get("process", get_db().settings.get().get("auto_process")):
            res["processing"] = emails.process_pending(limit=int(data.get("limit", 50)))
        return res

    if data.get("background", False):
        return jsonify(start_job("fetch", work)), 202
    return jsonify(work(lambda message: None))


@bp.post("/emails/process-pending")
def process_pending():
    data = json_body()
    limit = int(data.get("limit", 20))
    if data.get("background", False):
        return jsonify(start_job("process", lambda log: emails.process_pending(limit))), 202
    return jsonify(emails.process_pending(limit))


@bp.get("/emails/<email_id>")
def get_email(email_id):
    return jsonify(get_db().emails.get(email_id, include_deleted=True))


@bp.post("/emails/<email_id>/process")
def process(email_id):
    r = emails.process_email(email_id, force=flag("force", False))
    return jsonify({"email": _summary(r["email"]), "ticket": r["ticket"], "analysis": r["analysis"]})


@bp.delete("/emails/<email_id>")
def delete_email(email_id):
    return jsonify(_summary(emails.delete_email(email_id, purge=flag("purge", False))))


@bp.post("/analyze")
def analyze():
    d = json_body()
    if not d.get("body"):
        raise BadRequestError("'body' is required")
    return jsonify(EmailAnalyst().analyze(d.get("subject", ""), d["body"], d.get("sender_name", ""),
                                          d.get("sender_email", ""), d.get("received_at")))
