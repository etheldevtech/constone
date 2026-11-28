"""
Input validation (pydantic) and the ticket status rules.

Request bodies go through these models. Bad input becomes HTTP 422 with a
list of field errors. BadRequestError is for broken business rules (a name
that already exists, a status change that is not allowed...) and becomes
HTTP 400.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class BadRequestError(ValueError):
    """The request breaks a business rule. The API answers 400."""


# Forms and categories
class FieldType(str, Enum):
    text = "text"
    textarea = "textarea"
    number = "number"
    date = "date"
    datetime = "datetime"
    email = "email"
    phone = "phone"
    select = "select"
    multiselect = "multiselect"
    boolean = "boolean"


class FormField(BaseModel):
    name: str                       # snake_case key stored in ticket.fields, e.g. asset_tag
    label: str                      # shown to staff and to the AI, e.g. "Asset tag"
    type: FieldType = FieldType.text
    required: bool = False
    options: list[str] = Field(default_factory=list)   # for select / multiselect
    description: str = ""           # hint for the AI: what to extract
    example: str = ""               # example value, also a hint for the AI

    @field_validator("name")
    @classmethod
    def name_is_snake_case(cls, v: str) -> str:
        v = v.strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]*", v):
            raise ValueError("name must be snake_case (a-z, 0-9, _) and start with a letter")
        return v

    @field_validator("label")
    @classmethod
    def label_has_no_colon(cls, v: str) -> str:
        v = v.strip()
        if not v or ":" in v:        # the AI writes "Label: value", so ':' would break reading
            raise ValueError("label is required and must not contain ':'")
        return v

    @model_validator(mode="after")
    def choices_have_options(self):
        if self.type in (FieldType.select, FieldType.multiselect) and not self.options:
            raise ValueError(f"field '{self.name}' of type {self.type.value} needs options")
        return self


class FormIn(BaseModel):
    name: str
    description: str = ""
    fields: list[FormField] = Field(default_factory=list)
    cat_id: Optional[str] = Field(default=None, exclude=True)   # category to connect; not saved on the form

    @model_validator(mode="after")
    def names_and_labels_are_unique(self):
        names = [f.name for f in self.fields]
        labels = [f.label.lower() for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("field names must be unique within a form")
        if len(labels) != len(set(labels)):
            raise ValueError("field labels must be unique within a form")
        return self


class Priority(str, Enum):
    low = "Low"
    normal = "Normal"
    high = "High"
    urgent = "Urgent"


class CategoryIn(BaseModel):
    name: str
    description: str                # plain language; the main thing the AI reads
    form_id: Optional[str] = None
    examples: list[str] = Field(default_factory=list)   # example emails
    subject_keywords: list[str] = Field(default_factory=list)
    content_keywords: list[str] = Field(default_factory=list)
    default_priority: Priority = Priority.normal
    assigned_team: str = ""
    active: bool = True             # inactive categories are not offered to the AI

    @field_validator("name", "description")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be blank")
        return v.strip()


# Tickets
class TicketStatus(str, Enum):
    needs_review = "Needs Review"
    new = "New"
    assigned = "Assigned"
    in_progress = "In Progress"
    on_hold = "On Hold"
    resolved = "Resolved"
    closed = "Closed"
    rejected = "Rejected"


# Which status a ticket may move to next (diagram in docs/DATABASE.md)
STATUS_TRANSITIONS: dict[str, set[str]] = {
    "Needs Review": {"New", "Assigned", "Rejected"},
    "New": {"Assigned", "In Progress", "Needs Review", "Rejected", "Closed"},
    "Assigned": {"In Progress", "New", "On Hold", "Closed"},
    "In Progress": {"On Hold", "Resolved", "Assigned"},
    "On Hold": {"In Progress", "Closed"},
    "Resolved": {"Closed", "In Progress"},     # reopen allowed
    "Closed": {"In Progress"},                 # reopen allowed
    "Rejected": {"Needs Review"},
}


class Requester(BaseModel):
    name: str = ""
    email: str = ""


class TicketIn(BaseModel):
    """A ticket created by staff (not from an email)."""
    category_id: str
    subject: str = ""
    description: str = ""
    requester: Requester = Field(default_factory=Requester)
    fields: dict[str, Any] = Field(default_factory=dict)
    priority: Optional[Priority] = None
    assigned_team: Optional[str] = None
    assigned_to: Optional[str] = None
    created_by: str = "staff"


class TicketUpdate(BaseModel):
    subject: Optional[str] = None
    description: Optional[str] = None
    fields: Optional[dict[str, Any]] = None
    priority: Optional[Priority] = None
    assigned_team: Optional[str] = None
    assigned_to: Optional[str] = None
    updated_by: str = "staff"


class StatusUpdate(BaseModel):
    status: TicketStatus
    note: str = ""
    by: str = "staff"


class ReviewIn(BaseModel):
    """Staff check an AI-created ticket: approve it, or correct the category / fields."""
    action: Literal["approve", "correct"]
    category_id: Optional[str] = None
    fields: Optional[dict[str, Any]] = None
    note: str = ""
    by: str = "staff"
    add_as_example: bool = True


class EmailIn(BaseModel):
    """An email sent straight to the API (for testing, or a source other than Graph)."""
    subject: str = ""
    body: str
    sender_email: str = ""
    sender_name: str = ""
    received_at: Optional[str] = None
    mailbox: str = "manual"
