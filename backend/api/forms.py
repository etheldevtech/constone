"""
Forms and categories.

  GET    /api/forms                          list (?include_deleted=true)
  POST   /api/forms                          create {name, description, fields: [...], cat_id?}
  GET    /api/forms/field-types              supported field types
  GET    /api/forms/<id>                     one form
  PUT    /api/forms/<id>                     update; only the keys sent change (version + 1)
                                             cat_id (optional, not stored on the form) sets
                                             that category's form_id to this form
  DELETE /api/forms/<id>                     soft delete (refused while a category uses it)
  GET    /api/forms/<id>/template            the plain-text form the AI fills
  POST   /api/forms/<id>/parse               {text} -> values (try the form reader)

  GET    /api/categories                     list (?active_only=true&with_form=true)
  POST   /api/categories                     create
  GET    /api/categories/<id>                one category with its form (?with_form=false)
  PUT    /api/categories/<id>                update; only the keys sent change
  DELETE /api/categories/<id>                soft delete
  POST   /api/categories/<id>/examples       add an example email {text}
  DELETE /api/categories/<id>/examples/<n>   remove example number n (from 0)
  GET    /api/categories/<id>/suggest-keywords   keyword ideas from staff reviews (?top=10)
"""

from flask import Blueprint, jsonify, request

from backend.ai import feedback
from backend.ai.form_text import form_template, parse_filled_form
from backend.api.helpers import flag, json_body
from backend.db import get_db
from backend.schemas import FieldType
from backend.services import forms

bp = Blueprint("forms", __name__, url_prefix="/api")


# Forms
@bp.get("/forms")
def list_forms():
    return jsonify(get_db().forms.all(include_deleted=flag("include_deleted", False)))


@bp.post("/forms")
def create_form():
    return jsonify(forms.save_form(json_body())), 201


@bp.get("/forms/field-types")
def field_types():
    return jsonify([t.value for t in FieldType])


@bp.get("/forms/<form_id>")
def get_form(form_id):
    return jsonify(get_db().forms.get(form_id))


@bp.route("/forms/<form_id>", methods=["PUT", "PATCH"])
def update_form(form_id):
    return jsonify(forms.save_form(json_body(), form_id))


@bp.delete("/forms/<form_id>")
def delete_form(form_id):
    return jsonify(forms.delete_form(form_id))


@bp.get("/forms/<form_id>/template")
def form_template_text(form_id):
    return jsonify({"form_id": form_id, "template": form_template(get_db().forms.get(form_id))})


@bp.post("/forms/<form_id>/parse")
def parse_form(form_id):
    return jsonify(parse_filled_form(json_body().get("text", ""), get_db().forms.get(form_id)))


# Categories
@bp.get("/categories")
def list_categories():
    db = get_db()
    categories = db.categories.all(include_deleted=flag("include_deleted", False))
    if flag("active_only", False):
        categories = [c for c in categories if c.get("active", True)]
    if flag("with_form", False):
        all_forms = {f["id"]: f for f in db.forms.all()}
        for c in categories:
            c["form"] = all_forms.get(c.get("form_id"))
    return jsonify(categories)


@bp.post("/categories")
def create_category():
    return jsonify(forms.save_category(json_body())), 201


@bp.get("/categories/<category_id>")
def get_category(category_id):
    db = get_db()
    category = db.categories.get(category_id)
    if flag("with_form", True):
        category["form"] = db.forms.get(category["form_id"]) if category.get("form_id") else None
    return jsonify(category)


@bp.route("/categories/<category_id>", methods=["PUT", "PATCH"])
def update_category(category_id):
    return jsonify(forms.save_category(json_body(), category_id))


@bp.delete("/categories/<category_id>")
def delete_category(category_id):
    return jsonify(get_db().categories.delete(category_id))


@bp.post("/categories/<category_id>/examples")
def add_example(category_id):
    return jsonify(forms.add_example(category_id, json_body().get("text", ""))), 201


@bp.delete("/categories/<category_id>/examples/<int:index>")
def remove_example(category_id, index):
    return jsonify(forms.remove_example(category_id, index))


@bp.get("/categories/<category_id>/suggest-keywords")
def suggest_keywords(category_id):
    return jsonify(feedback.suggest_keywords(category_id, top_n=int(request.args.get("top", 10))))
