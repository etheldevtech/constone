"""
Configuration.

Secrets and machine settings come from environment variables. Put them in
backend/.env (copy backend/.env.example). A real environment variable wins
over the same key in .env.

DEFAULT_SETTINGS are the runtime settings that staff can change with
PUT /api/settings. They are stored in data/settings.json.
"""

import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent


def _load_env_file(path: Path) -> None:
    """Read KEY=VALUE lines into os.environ (no extra package needed)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env_file(BACKEND_DIR / ".env")

DATA_DIR = Path(os.environ.get("DATA_DIR", BACKEND_DIR / "data"))

# Microsoft Graph: Azure AD app, client-credentials flow
GRAPH_TENANT_ID = os.environ.get("GRAPH_TENANT_ID", "")
GRAPH_CLIENT_ID = os.environ.get("GRAPH_CLIENT_ID", "")
GRAPH_CLIENT_SECRET = os.environ.get("GRAPH_CLIENT_SECRET", "")
GRAPH_CONFIGURED = bool(GRAPH_TENANT_ID and GRAPH_CLIENT_ID and GRAPH_CLIENT_SECRET)

# Local LLM (Ollama)
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")

# REST API
API_HOST = os.environ.get("API_HOST", "127.0.0.1")
API_PORT = int(os.environ.get("API_PORT", "5000"))

DEFAULT_SETTINGS = {
    # AI
    "confidence_threshold": 0.60,       # below this the ticket gets status "Needs Review"
    "similarity_threshold": 0.80,       # how alike the two filled forms must be
    "max_retries": 1,                   # the similar agent retries once only
    "few_shot_examples_per_category": 2,
    "llm_model": OLLAMA_MODEL,
    # Fetching mail (Graph API)
    "mailboxes": [],                    # e.g. ["support@company.example"]
    "sender_filter": [],                # only these addresses / "@domain"s (empty = everyone)
    "subject_filter": [],               # only subjects containing one of these (empty = all)
    "after_fetch_action": "mark_read",  # none | mark_read | delete
    "only_unread": True,
    "fetch_interval_minutes": 5,
    "initial_lookback_minutes": 1440,   # the first fetch of a mailbox looks back 24 hours
    "last_fetch_at": {},                # mailbox -> received time of the newest mail fetched
    "auto_process": True,               # run the AI right after fetching
}
