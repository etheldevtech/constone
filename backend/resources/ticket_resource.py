"""
ticket_resource.py  (Week 5-6: Ticket Resource - CRUD + update status)

  GET    /api/tickets                 ?status=New,Assigned&category_id=&needs_review=true
                                      &q=&assigned_team=&sort=-created_at&page=1&page_size=50
  GET    /api/tickets/summary         counts by status / category
  GET    /api/tickets/statuses        statuses + allowed transitions
  POST   /api/tickets                 manual create {category_id, subject, fields, ...}
  GET    /api/tickets/<id>            get (?include_deleted=true)
  PUT    /api/tickets/<id>            update subject / description / fields / priority / assignment
  PATCH  /api/tickets/<id>/status     {status, note, by}
  POST   /api/tickets/<id>/review     {action: approve|correct, category_id?, fields?, by, note}
  DELETE /api/tickets/<id>            soft delete
  POST   /api/tickets/<id>/restore    undo soft delete
"""

from flask import Blueprint, jsonify, request

from backend.models import STATUS_TRANSITIONS, TicketStatus
from backend.resources.common import arg_bool, body
from backend.services import ticket_service

tickets_bp = Blueprint("tickets", __name__, url_prefix="/api/tickets")


@tickets_bp.get("")
def list_tickets():
    a = request.args
    return jsonify(ticket_service.list_tickets(
        status=a.get("status"), category_id=a.get("category_id"),
        needs_review=arg_bool("needs_review"), q=a.get("q"), assigned_team=a.get("assigned_team"),
        include_deleted=arg_bool("include_deleted", False), sort=a.get("sort", "-created_at"),
        page=int(a.get("page", 1)), page_size=min(200, int(a.get("page_size", 50)))))


@tickets_bp.get("/summary")
def summary():
    return jsonify(ticket_service.ticket_summary())


@tickets_bp.get("/statuses")
def statuses():
    return jsonify({"statuses": [s.value for s in TicketStatus],
                    "transitions": {k: sorted(v) for k, v in STATUS_TRANSITIONS.items()}})


@tickets_bp.post("")
def create_ticket():
    return jsonify(ticket_service.create_ticket(body())), 201


@tickets_bp.get("/<ticket_id>")
def get_ticket(ticket_id):
    return jsonify(ticket_service.get_ticket(ticket_id, include_deleted=arg_bool("include_deleted", False)))


@tickets_bp.put("/<ticket_id>")
@tickets_bp.patch("/<ticket_id>")
def update_ticket(ticket_id):
    return jsonify(ticket_service.update_ticket(ticket_id, body()))


@tickets_bp.patch("/<ticket_id>/status")
@tickets_bp.post("/<ticket_id>/status")
def update_status(ticket_id):
    return jsonify(ticket_service.update_status(ticket_id, body()))


@tickets_bp.post("/<ticket_id>/review")
def review(ticket_id):
    return jsonify(ticket_service.review_ticket(ticket_id, body()))


@tickets_bp.delete("/<ticket_id>")
def delete_ticket(ticket_id):
    return jsonify(ticket_service.delete_ticket(ticket_id, by=request.args.get("by", "staff")))


@tickets_bp.post("/<ticket_id>/restore")
def restore_ticket(ticket_id):
    return jsonify(ticket_service.restore_ticket(ticket_id))
