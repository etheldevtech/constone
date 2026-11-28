"""
JSON-file database (prototype: no database server needed).

Every table is one file in data/:   {"meta": {"next_id": 3}, "items": [{...}, ...]}

    forms.json        FRM-001          form designs (a list of fields)
    categories.json   CAT-001          request categories; each one points to a form
    emails.json       EML-000001       emails from Graph, .eml files or the API
    tickets.json      TCK-2026-00001   tickets
    corrections.json  COR-000001       staff reviews of AI results (the feedback loop)
    settings.json     one object       runtime settings (see config.DEFAULT_SETTINGS)

Every record gets id, created_at, updated_at and is_deleted; delete() is a soft
delete. Only this file knows about JSON, so moving to a real database means
changing this file only. See docs/DATABASE.md.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from backend import config


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class NotFoundError(KeyError):
    """The id does not exist (or is deleted). The API answers 404."""


def _retry(action):
    """On Windows, OneDrive or antivirus can lock a file for a moment after it is written."""
    for attempt in range(8):
        try:
            return action()
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.05 * (attempt + 1))


def read_json(path: Path):
    def read():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return _retry(read)


def write_json(path: Path, data) -> None:
    """Write a .tmp file, then swap it in, so a crash never leaves half a file."""
    tmp = path.with_suffix(path.suffix + ".tmp")

    def write():
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    _retry(write)


class JsonTable:
    """One table. The methods match what a repository over a real database offers."""

    def __init__(self, path: Path, id_prefix: str, id_digits: int):
        self.path = path
        self.id_prefix = id_prefix
        self.id_digits = id_digits
        self.lock = threading.RLock()
        if not path.exists():
            write_json(path, {"meta": {"next_id": 1}, "items": []})

    def all(self, include_deleted: bool = False) -> list[dict]:
        with self.lock:
            items = read_json(self.path)["items"]
        return [i for i in items if include_deleted or not i.get("is_deleted")]

    def get(self, item_id: str, include_deleted: bool = False) -> dict:
        for item in self.all(include_deleted):
            if item["id"] == item_id:
                return item
        raise NotFoundError(item_id)

    def find(self, include_deleted: bool = False, **equals) -> list[dict]:
        """Records where every given key has the given value, e.g. find(email_id="EML-000001")."""
        return [i for i in self.all(include_deleted)
                if all(i.get(key) == value for key, value in equals.items())]

    def insert(self, item: dict) -> dict:
        with self.lock:
            data = read_json(self.path)
            item = copy.deepcopy(item)
            if not item.get("id"):
                item["id"] = f"{self.id_prefix}{data['meta']['next_id']:0{self.id_digits}d}"
                data["meta"]["next_id"] += 1
            item.setdefault("created_at", now_iso())
            item["updated_at"] = item["created_at"]
            item.setdefault("is_deleted", False)
            data["items"].append(item)
            write_json(self.path, data)
            return item

    def update(self, item_id: str, patch: dict, include_deleted: bool = False) -> dict:
        """Change only the keys in patch. id and created_at can never change."""
        with self.lock:
            data = read_json(self.path)
            for item in data["items"]:
                if item["id"] == item_id and (include_deleted or not item.get("is_deleted")):
                    item.update({k: v for k, v in copy.deepcopy(patch).items()
                                 if k not in ("id", "created_at")})
                    item["updated_at"] = now_iso()
                    write_json(self.path, data)
                    return item
        raise NotFoundError(item_id)

    def delete(self, item_id: str) -> dict:
        """Soft delete: the record stays in the file with is_deleted = true."""
        return self.update(item_id, {"is_deleted": True, "deleted_at": now_iso()})

    def restore(self, item_id: str) -> dict:
        return self.update(item_id, {"is_deleted": False, "deleted_at": None}, include_deleted=True)


class SettingsFile:
    """settings.json holds one object. Keys it does not have come from DEFAULT_SETTINGS."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        if not path.exists():
            write_json(path, copy.deepcopy(config.DEFAULT_SETTINGS))

    def get(self) -> dict:
        with self.lock:
            stored = read_json(self.path)
        return {**copy.deepcopy(config.DEFAULT_SETTINGS), **stored}

    def update(self, patch: dict) -> dict:
        with self.lock:
            data = {**self.get(), **patch}
            write_json(self.path, data)
            return data


class Database:
    def __init__(self, data_dir: Path | None = None):
        self.data_dir = Path(data_dir or config.DATA_DIR)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        d = self.data_dir
        self.forms = JsonTable(d / "forms.json", "FRM-", 3)
        self.categories = JsonTable(d / "categories.json", "CAT-", 3)
        self.emails = JsonTable(d / "emails.json", "EML-", 6)
        self.tickets = JsonTable(d / "tickets.json", f"TCK-{datetime.now().year}-", 5)
        self.corrections = JsonTable(d / "corrections.json", "COR-", 6)
        self.settings = SettingsFile(d / "settings.json")


_db: Database | None = None


def get_db() -> Database:
    """The shared database in config.DATA_DIR."""
    global _db
    if _db is None:
        _db = Database()
    return _db


def set_db(db: Database) -> None:
    """Point everything at another database (the tests use a temporary folder)."""
    global _db
    _db = db
