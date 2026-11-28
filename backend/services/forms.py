"""
Forms and categories.

A form is a list of fields. A category is one kind of request; the AI reads
its name, description, keywords and examples, then fills the category's form.
"""

from __future__ import annotations

from backend.db import get_db
from backend.schemas import BadRequestError, CategoryIn, FormIn


def save_form(data: dict, form_id: str | None = None) -> dict:
    """Create a form, or update one when form_id is given (only the keys sent change; version + 1).
    With cat_id, that category's form_id is set to this form."""
    db = get_db()
    current = db.forms.get(form_id) if form_id else None
    if current:
        data = {"name": current["name"], "description": current["description"],
                "fields": current["fields"], **data}
    form_in = FormIn.model_validate(data)
    form, cat_id = form_in.model_dump(mode="json"), form_in.cat_id
    if any(f["id"] != form_id and f["name"].lower() == form["name"].lower() for f in db.forms.all()):
        raise BadRequestError(f"form '{form['name']}' already exists")
    if cat_id and not db.categories.find(id=cat_id):
        raise BadRequestError(f"cat_id '{cat_id}' does not exist")
    if current:
        # Tickets keep the version they were filled with (ticket.ai.form_version)
        form = db.forms.update(form_id, {**form, "version": current.get("version", 1) + 1})
    else:
        form = db.forms.insert({**form, "version": 1})
    if cat_id:
        db.categories.update(cat_id, {"form_id": form["id"]})
    return form


def delete_form(form_id: str) -> dict:
    db = get_db()
    used_by = db.categories.find(form_id=form_id)
    if used_by:
        raise BadRequestError(f"form is used by categories: {', '.join(c['name'] for c in used_by)}")
    return db.forms.delete(form_id)


def save_category(data: dict, category_id: str | None = None) -> dict:
    """Create a category, or update one when category_id is given (only the keys sent change)."""
    db = get_db()
    if category_id:
        current = db.categories.get(category_id)
        data = {**{k: current[k] for k in CategoryIn.model_fields if k in current}, **data}
    category = CategoryIn.model_validate(data).model_dump(mode="json")
    if category["form_id"] and not db.forms.find(id=category["form_id"]):
        raise BadRequestError(f"form_id '{category['form_id']}' does not exist")
    if any(c["id"] != category_id and c["name"].lower() == category["name"].lower()
           for c in db.categories.all()):
        raise BadRequestError(f"category '{category['name']}' already exists")
    if category_id:
        return db.categories.update(category_id, category)
    return db.categories.insert(category)


def add_example(category_id: str, text: str) -> dict:
    db = get_db()
    examples = db.categories.get(category_id).get("examples", [])
    text = (text or "").strip()
    if not text:
        raise BadRequestError("example text is required")
    if text not in examples:
        examples.append(text)
    return db.categories.update(category_id, {"examples": examples})


def remove_example(category_id: str, index: int) -> dict:
    db = get_db()
    examples = db.categories.get(category_id).get("examples", [])
    if not 0 <= index < len(examples):
        raise BadRequestError("example index out of range")
    examples.pop(index)
    return db.categories.update(category_id, {"examples": examples})
