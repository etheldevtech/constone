"""
form_resource.py  (Week 3-4: Form Resource - Category & Form Design)

Forms
  GET    /api/forms                     list forms
  POST   /api/forms                     create form {name, description, fields:[...]}
  GET    /api/forms/<id>                get form
  PUT    /api/forms/<id>                update form (version +1)
  DELETE /api/forms/<id>                soft delete (blocked if a category uses it)
  GET    /api/forms/<id>/template       the plain-text form the AI fills
  POST   /api/forms/<id>/parse          {text} -> values (test the form reader)
  GET    /api/forms/field-types         supported field types

Categories
  GET    /api/categories                ?active_only=true&with_form=true
  POST   /api/categories                create
  GET    /api/categories/<id>           ?with_form=true
  PUT    /api/categories/<id>           update (partial allowed)
  DELETE /api/categories/<id>           soft delete
  POST   /api/categories/<id>/examples  {text} add example email
  DELETE /api/categories/<id>/examples/<index>
  GET    /api/categories/<id>/suggest-keywords   (fine tune)
"""

from flask import Blueprint, jsonify, request

from backend.models import FieldType
from backend.resources.common import arg_bool, body
from backend.services import fine_tune, form_service
from backend.services.form_parser import parse_filled_form, render_form_template

forms_bp = Blueprint("forms", __name__, url_prefix="/api/forms")
categories_bp = Blueprint("categories", __name__, url_prefix="/api/categories")


# Forms
@forms_bp.get("")
def list_forms():
    return jsonify(form_service.list_forms(include_deleted=arg_bool("include_deleted", False)))


@forms_bp.post("")
def create_form():
    return jsonify(form_service.create_form(body())), 201


@forms_bp.get("/field-types")
def field_types():
    return jsonify([t.value for t in FieldType])


@forms_bp.get("/<form_id>")
def get_form(form_id):
    return jsonify(form_service.get_form(form_id))


@forms_bp.put("/<form_id>")
@forms_bp.patch("/<form_id>")
def update_form(form_id):
    return jsonify(form_service.update_form(form_id, body()))


@forms_bp.delete("/<form_id>")
def delete_form(form_id):
    return jsonify(form_service.delete_form(form_id))


@forms_bp.get("/<form_id>/template")
def form_template(form_id):
    form = form_service.get_form(form_id)
    return jsonify({"form_id": form_id, "template": render_form_template(form, include_hints=True)})


@forms_bp.post("/<form_id>/parse")
def parse_form(form_id):
    form = form_service.get_form(form_id)
    return jsonify(parse_filled_form(body().get("text", ""), form))


# Categories
@categories_bp.get("")
def list_categories():
    cats = form_service.list_categories(include_inactive=not arg_bool("active_only", False),
                                        include_deleted=arg_bool("include_deleted", False))
    if arg_bool("with_form", False):
        forms = {f["id"]: f for f in form_service.list_forms()}
        for c in cats:
            c["form"] = forms.get(c.get("form_id"))
    return jsonify(cats)


@categories_bp.post("")
def create_category():
    return jsonify(form_service.create_category(body())), 201


@categories_bp.get("/<category_id>")
def get_category(category_id):
    return jsonify(form_service.get_category(category_id, with_form=arg_bool("with_form", True)))


@categories_bp.put("/<category_id>")
@categories_bp.patch("/<category_id>")
def update_category(category_id):
    return jsonify(form_service.update_category(category_id, body()))


@categories_bp.delete("/<category_id>")
def delete_category(category_id):
    return jsonify(form_service.delete_category(category_id))


@categories_bp.post("/<category_id>/examples")
def add_example(category_id):
    return jsonify(form_service.add_example(category_id, body().get("text", ""))), 201


@categories_bp.delete("/<category_id>/examples/<int:index>")
def remove_example(category_id, index):
    return jsonify(form_service.remove_example(category_id, index))


@categories_bp.get("/<category_id>/suggest-keywords")
def suggest_keywords(category_id):
    top = int(request.args.get("top", 10))
    return jsonify(fine_tune.suggest_keywords(category_id, top_n=top))
