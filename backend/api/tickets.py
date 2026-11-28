"""
Tickets.

  GET    /api/tickets                 list: ?status=New,Assigned &category_id= &needs_review=true &q=
                                      &assigned_team= &sort=-created_at &page=1 &page_size=50
  POST   /api/tickets                 create by hand {category_id, subject, fields, ...}
  GET    /api/tickets/summary         counts by status and by category
  GET    /api/tickets/statuses        every status + the allowed next statuses
  GET    /api/tickets/<id>            one ticket (?include_deleted=true)
  PUT    /api/tickets/<id>            edit subject / description / fields / priority / assignment
  PATCH  /api/tickets/<id>/status     {status, note, by}
  POST   /api/tickets/<id>/review     {action: approve | correct, category_id, fields, note, by}
  DELETE /api/tickets/<id>            soft delete (?by=)
  POST   /api/tickets/<id>/restore    undo the delete
"""

from collections import Counter

from flask import Blueprint, jsonify, request

from backend.api.helpers import flag, json_body
from backend.db import get_db
from backend.schemas import STATUS_TRANSITIONS, TicketStatus
from backend.services import tickets

bp = Blueprint("tickets", __name__, url_prefix="/api")


@bp.get("/tickets")
def list_tickets():
    a = request.args
    return jsonify(tickets.list_tickets(
        status=a.get("status"), category_id=a.get("category_id"), needs_review=flag("needs_review"),
        q=a.get("q"), assigned_team=a.get("assigned_team"), include_deleted=flag("include_deleted", False),
        sort=a.get("sort", "-created_at"), page=int(a.get("page", 1)),
        page_size=min(200, int(a.get("page_size", 50)))))


@bp.post("/tickets")
def create_ticket():
    return jsonify(tickets.create_ticket(json_body())), 201


@bp.get("/tickets/summary")
def summary():
    items = get_db().tickets.all()
    return jsonify({"total": len(items),
                    "by_status": dict(Counter(t["status"] for t in items)),
                    "by_category": dict(Counter(t.get("category_name") or "(none)" for t in items))})


@bp.get("/tickets/statuses")
def statuses():
    return jsonify({"statuses": [s.value for s in TicketStatus],
                    "transitions": {k: sorted(v) for k, v in STATUS_TRANSITIONS.items()}})


@bp.get("/tickets/<ticket_id>")
def get_ticket(ticket_id):
    return jsonify(get_db().tickets.get(ticket_id, include_deleted=flag("include_deleted", False)))


@bp.route("/tickets/<ticket_id>", methods=["PUT", "PATCH"])
def update_ticket(ticket_id):
    return jsonify(tickets.update_ticket(ticket_id, json_body()))


@bp.route("/tickets/<ticket_id>/status", methods=["PATCH", "POST"])
def update_status(ticket_id):
    return jsonify(tickets.update_status(ticket_id, json_body()))


@bp.post("/tickets/<ticket_id>/review")
def review(ticket_id):
    return jsonify(tickets.review_ticket(ticket_id, json_body()))


@bp.delete("/tickets/<ticket_id>")
def delete_ticket(ticket_id):
    db = get_db()
    db.tickets.update(ticket_id, {"deleted_by": request.args.get("by", "staff")})
    return jsonify(db.tickets.delete(ticket_id))


@bp.post("/tickets/<ticket_id>/restore")
def restore_ticket(ticket_id):
    return jsonify(get_db().tickets.restore(ticket_id))
