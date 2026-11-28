"""
email_resource.py  (Week 1-2: Graph API + AI analyst)

  GET    /api/emails                    ?status=pending|processed|failed
  GET    /api/emails/<id>
  POST   /api/emails                    {subject, body, sender_email, sender_name}  (manual / testing)
  POST   /api/emails/import             multipart file=<.eml>  (or raw .eml bytes)
  POST   /api/emails/fetch              fetch from Graph {mailboxes?, since?, dry_run?, background?}
  POST   /api/emails/<id>/process       run AI -> ticket (?force=true to re-run)
  POST   /api/emails/process-pending    {limit}
  DELETE /api/emails/<id>               soft delete (?purge=true removes personal content)

  POST   /api/analyze                   {subject, body, sender_*} -> AI result, nothing saved
"""

from flask import Blueprint, jsonify, request

from backend.resources.common import arg_bool, body, start_job
from backend.services import email_service
from backend.services.analyst import EmailAnalyst
from backend.services.form_service import ValidationError
from backend.storage.db import get_db

emails_bp = Blueprint("emails", __name__, url_prefix="/api/emails")
analyze_bp = Blueprint("analyze", __name__, url_prefix="/api/analyze")


def _brief(e: dict) -> dict:
    return {k: e.get(k) for k in ("id", "source", "mailbox", "subject", "sender_name", "sender_email",
                                  "received_at", "language", "status", "attempts", "error", "ticket_id")}


@emails_bp.get("")
def list_emails():
    items = get_db().emails.all(include_deleted=arg_bool("include_deleted", False))
    if request.args.get("status"):
        items = [e for e in items if e.get("status") == request.args["status"]]
    items.sort(key=lambda e: e.get("received_at") or "", reverse=True)
    return jsonify([_brief(e) for e in items])


@emails_bp.get("/<email_id>")
def get_email(email_id):
    return jsonify(get_db().emails.get(email_id, include_deleted=True))


@emails_bp.post("")
def create_email():
    data = body()
    email, created = email_service.create_email(data)
    result = {"email": _brief(email), "created": created}
    if arg_bool("process", False):
        r = email_service.process_email(email["id"])
        result.update(ticket=r["ticket"])
    return jsonify(result), 201 if created else 200


@emails_bp.post("/import")
def import_eml():
    f = request.files.get("file")
    raw = f.read() if f else request.get_data()
    if not raw:
        raise ValidationError("send an .eml file as multipart field 'file' or as the raw body")
    email, created = email_service.import_eml(raw)
    result = {"email": _brief(email), "created": created}
    if arg_bool("process", False):
        r = email_service.process_email(email["id"])
        result.update(ticket=r["ticket"])
    return jsonify(result), 201 if created else 200


@emails_bp.post("/fetch")
def fetch():
    data = body()

    def work(log):
        res = email_service.fetch_from_graph(mailboxes=data.get("mailboxes"), since_iso=data.get("since"),
                                             dry_run=bool(data.get("dry_run", False)))
        log(f"fetched: {len(res['stored'])} new, {res['duplicates']} duplicates, {res['filtered']} filtered")
        if not data.get("dry_run") and data.get("process", get_db().settings.get().get("auto_process")):
            res["processing"] = email_service.process_pending(limit=int(data.get("limit", 50)))
        return res

    if data.get("background", False):
        return jsonify(start_job("fetch", work)), 202
    return jsonify(work(lambda m: None))


@emails_bp.post("/<email_id>/process")
def process(email_id):
    r = email_service.process_email(email_id, force=arg_bool("force", False))
    return jsonify({"email": _brief(r["email"]), "ticket": r["ticket"], "analysis": r["analysis"]})


@emails_bp.post("/process-pending")
def process_pending():
    data = body()
    if data.get("background", False):
        return jsonify(start_job("process", lambda log: email_service.process_pending(int(data.get("limit", 20))))), 202
    return jsonify(email_service.process_pending(limit=int(data.get("limit", 20))))


@emails_bp.delete("/<email_id>")
def delete_email(email_id):
    if arg_bool("purge", False):
        email_service.purge_email(email_id)
    return jsonify(_brief(get_db().emails.delete(email_id)))


@analyze_bp.post("")
def analyze():
    """Playground: analyse an email without saving anything."""
    d = body()
    if not d.get("body"):
        raise ValidationError("'body' is required")
    result = EmailAnalyst().analyze(d.get("subject", ""), d["body"], d.get("sender_name", ""),
                                    d.get("sender_email", ""), d.get("received_at"))
    return jsonify(result)
