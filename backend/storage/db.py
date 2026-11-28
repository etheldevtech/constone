"""
db.py
Registry of all JSON tables (the "database" for now). See docs/DB_DESIGN.md.

    forms.json        FRM-001          form designs (list of fields)
    categories.json   CAT-001          request categories -> form_id
    emails.json       EML-000001       raw + cleaned emails fetched from Graph / imported
    tickets.json      TCK-2026-00001   tickets created from emails or manually
    corrections.json  COR-000001       staff corrections of AI results (feedback loop)
    settings.json     (single doc)     runtime settings (threshold, mailboxes, filters...)
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from backend import config
from backend.storage.json_store import JsonDocument, JsonTable

DEFAULT_SETTINGS = {
    # AI
    "confidence_threshold": 0.60,      # below -> ticket status "Needs Review"
    "similarity_threshold": 0.80,      # agreement needed between the 2 fill-form agents
    "max_retries": 1,                  # similarity agent: retry once only
    "few_shot_examples_per_category": 2,
    "llm_model": config.OLLAMA_MODEL,
    # Email fetch (Graph API)
    "mailboxes": [],                   # e.g. ["support@company.example"]
    "sender_filter": [],               # only accept these senders (empty = all)
    "subject_filter": [],              # only accept subjects containing any of these (empty = all)
    "after_fetch_action": "mark_read",  # none | mark_read | delete
    "only_unread": True,
    "fetch_interval_minutes": 5,
    "initial_lookback_minutes": 1440,
    "last_fetch_at": {},               # mailbox -> ISO time of last successful fetch
    "auto_process": True,              # run AI right after fetching
}


class Database:
    def __init__(self, data_dir: Path | None = None):
        self.data_dir = Path(data_dir or config.DATA_DIR)
        year = datetime.now().year
        self.forms = JsonTable(self.data_dir / "forms.json", lambda n: f"FRM-{n:03d}")
        self.categories = JsonTable(self.data_dir / "categories.json", lambda n: f"CAT-{n:03d}")
        self.emails = JsonTable(self.data_dir / "emails.json", lambda n: f"EML-{n:06d}")
        self.tickets = JsonTable(self.data_dir / "tickets.json", lambda n: f"TCK-{year}-{n:05d}")
        self.corrections = JsonTable(self.data_dir / "corrections.json", lambda n: f"COR-{n:06d}")
        self.settings = JsonDocument(self.data_dir / "settings.json", DEFAULT_SETTINGS)


_db: Database | None = None


def get_db() -> Database:
    global _db
    if _db is None:
        _db = Database()
    return _db


def set_db(db: Database) -> None:
    """Used by tests to point everything at a temporary folder."""
    global _db
    _db = db
