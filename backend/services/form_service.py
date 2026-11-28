"""
form_service.py  (Week 3-4: Form Resource - Category & Form Design)
Business logic for forms and categories, on top of the JSON tables.
"""

from __future__ import annotations

from backend.models import CategoryIn, FormIn
from backend.storage.db import get_db
from backend.storage.json_store import NotFoundError


class ValidationError(ValueError):
    pass


# Forms
def list_forms(include_deleted: bool = False) -> list[dict]:
    return get_db().forms.all(include_deleted=include_deleted)


def get_form(form_id: str) -> dict:
    return get_db().forms.get(form_id)


def create_form(data: dict) -> dict:
    form = FormIn.model_validate(data).model_dump(mode="json")
    db = get_db()
    if db.forms.find(lambda f: f["name"].lower() == form["name"].lower()):
        raise ValidationError(f"form '{form['name']}' already exists")
    form["version"] = 1
    return db.forms.insert(form)


def update_form(form_id: str, data: dict) -> dict:
    db = get_db()
    current = db.forms.get(form_id)
    merged = {**{k: current[k] for k in ("name", "description", "fields")}, **data}
    form = FormIn.model_validate(merged).model_dump(mode="json")
    if db.forms.find(lambda f: f["id"] != form_id and f["name"].lower() == form["name"].lower()):
        raise ValidationError(f"form '{form['name']}' already exists")
    form["version"] = current.get("version", 1) + 1   # tickets keep the version they used
    return db.forms.update(form_id, form)


def delete_form(form_id: str) -> dict:
    db = get_db()
    used_by = db.categories.find(form_id=form_id)
    if used_by:
        names = ", ".join(c["name"] for c in used_by)
        raise ValidationError(f"form is used by categories: {names}")
    return db.forms.delete(form_id)


# Categories
def list_categories(include_inactive: bool = True, include_deleted: bool = False) -> list[dict]:
    cats = get_db().categories.all(include_deleted=include_deleted)
    if not include_inactive:
        cats = [c for c in cats if c.get("active", True)]
    return cats


def get_category(category_id: str, with_form: bool = False) -> dict:
    cat = get_db().categories.get(category_id)
    if with_form:
        cat["form"] = get_form(cat["form_id"]) if cat.get("form_id") else None
    return cat


def find_category_by_name(name: str) -> dict | None:
    name = (name or "").strip().lower()
    for c in list_categories():
        if c["name"].lower() == name:
            return c
    return None


def _check_category(cat: dict, exclude_id: str | None = None) -> None:
    db = get_db()
    if cat.get("form_id"):
        try:
            db.forms.get(cat["form_id"])
        except NotFoundError:
            raise ValidationError(f"form_id '{cat['form_id']}' does not exist")
    if db.categories.find(lambda c: c["id"] != exclude_id and c["name"].lower() == cat["name"].lower()):
        raise ValidationError(f"category '{cat['name']}' already exists")


def create_category(data: dict) -> dict:
    cat = CategoryIn.model_validate(data).model_dump(mode="json")
    _check_category(cat)
    return get_db().categories.insert(cat)


def update_category(category_id: str, data: dict) -> dict:
    db = get_db()
    current = db.categories.get(category_id)
    editable = CategoryIn.model_fields.keys()
    merged = {**{k: current.get(k) for k in editable if k in current}, **data}
    cat = CategoryIn.model_validate(merged).model_dump(mode="json")
    _check_category(cat, exclude_id=category_id)
    return db.categories.update(category_id, cat)


def delete_category(category_id: str) -> dict:
    return get_db().categories.delete(category_id)


def add_example(category_id: str, text: str, source: str = "manual") -> dict:
    db = get_db()
    cat = db.categories.get(category_id)
    text = (text or "").strip()
    if not text:
        raise ValidationError("example text is required")
    examples = cat.get("examples", [])
    if text not in examples:
        examples.append(text)
    return db.categories.update(category_id, {"examples": examples})


def remove_example(category_id: str, index: int) -> dict:
    db = get_db()
    cat = db.categories.get(category_id)
    examples = cat.get("examples", [])
    if not 0 <= index < len(examples):
        raise ValidationError("example index out of range")
    examples.pop(index)
    return db.categories.update(category_id, {"examples": examples})
