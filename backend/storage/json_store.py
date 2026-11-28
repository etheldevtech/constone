"""
json_store.py
A tiny "table" abstraction over a JSON file. Each table is one file:

    { "meta": {"next_id": 3}, "items": [ {...}, {...} ] }

The public methods (all / get / find / insert / update / delete) mirror what a
repository over a real database would offer, so the storage can later be swapped
for SQL / MongoDB without touching the services or API layer.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class NotFoundError(KeyError):
    pass


def _retry(fn, attempts: int = 8):
    """Windows: OneDrive / antivirus may lock a file for a moment right after it is written."""
    for i in range(attempts):
        try:
            return fn()
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.05 * (i + 1))


def _load_json(path: Path):
    def read():
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return _retry(read)


def _dump_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")

    def write():
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    _retry(write)


class JsonTable:
    def __init__(self, path: Path, id_format: Callable[[int], str]):
        self.path = Path(path)
        self.id_format = id_format
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write({"meta": {"next_id": 1}, "items": []})

    # low-level file access
    def _read(self) -> dict:
        return _load_json(self.path)

    def _write(self, data: dict) -> None:
        _dump_json(self.path, data)

    # queries
    def all(self, include_deleted: bool = False) -> list[dict]:
        with self._lock:
            items = self._read()["items"]
        if not include_deleted:
            items = [i for i in items if not i.get("is_deleted")]
        return copy.deepcopy(items)

    def get(self, item_id: str, include_deleted: bool = False) -> dict:
        for item in self.all(include_deleted=True):
            if item["id"] == item_id:
                if item.get("is_deleted") and not include_deleted:
                    break
                return item
        raise NotFoundError(item_id)

    def find(self, predicate: Callable[[dict], bool] | None = None,
             include_deleted: bool = False, **equals: Any) -> list[dict]:
        out = []
        for item in self.all(include_deleted=include_deleted):
            if any(item.get(k) != v for k, v in equals.items()):
                continue
            if predicate and not predicate(item):
                continue
            out.append(item)
        return out

    def find_one(self, **equals: Any) -> dict | None:
        found = self.find(**equals)
        return found[0] if found else None

    # commands
    def insert(self, item: dict) -> dict:
        with self._lock:
            data = self._read()
            item = copy.deepcopy(item)
            if not item.get("id"):
                item["id"] = self.id_format(data["meta"]["next_id"])
                data["meta"]["next_id"] += 1
            item.setdefault("created_at", now_iso())
            item["updated_at"] = item["created_at"]
            item.setdefault("is_deleted", False)
            data["items"].append(item)
            self._write(data)
            return copy.deepcopy(item)

    def insert_many(self, items: Iterable[dict]) -> list[dict]:
        return [self.insert(i) for i in items]

    def update(self, item_id: str, patch: dict, include_deleted: bool = False) -> dict:
        with self._lock:
            data = self._read()
            for idx, item in enumerate(data["items"]):
                if item["id"] != item_id:
                    continue
                if item.get("is_deleted") and not include_deleted:
                    break
                patch = {k: v for k, v in copy.deepcopy(patch).items()
                         if k not in ("id", "created_at")}
                item.update(patch)
                item["updated_at"] = now_iso()
                data["items"][idx] = item
                self._write(data)
                return copy.deepcopy(item)
        raise NotFoundError(item_id)

    def delete(self, item_id: str, soft: bool = True) -> dict:
        if soft:
            return self.update(item_id, {"is_deleted": True, "deleted_at": now_iso()})
        with self._lock:
            data = self._read()
            for idx, item in enumerate(data["items"]):
                if item["id"] == item_id:
                    data["items"].pop(idx)
                    self._write(data)
                    return item
        raise NotFoundError(item_id)

    def restore(self, item_id: str) -> dict:
        return self.update(item_id, {"is_deleted": False, "deleted_at": None},
                           include_deleted=True)

    def count(self) -> int:
        return len(self.all())


class JsonDocument:
    """A single JSON object (used for settings / state)."""

    def __init__(self, path: Path, defaults: dict):
        self.path = Path(path)
        self._lock = threading.RLock()
        self.defaults = defaults
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write(copy.deepcopy(defaults))

    def _write(self, data: dict) -> None:
        _dump_json(self.path, data)

    def get(self) -> dict:
        with self._lock:
            data = _load_json(self.path)
        merged = copy.deepcopy(self.defaults)
        merged.update(data)
        return merged

    def update(self, patch: dict) -> dict:
        with self._lock:
            data = self.get()
            data.update(patch)
            self._write(data)
            return data
