"""
graph_client.py  (Week 1: Graph API)
Microsoft Graph mail access with OAuth 2.0 client credentials (MSAL).
App permissions needed: Mail.Read (fetch) + Mail.ReadWrite (mark read / delete).
"""

from __future__ import annotations

import time
from typing import Iterator

import requests

from backend import config

GRAPH = "https://graph.microsoft.com/v1.0"
SELECT = ("id,internetMessageId,conversationId,subject,from,toRecipients,ccRecipients,"
          "receivedDateTime,body,uniqueBody,isRead,hasAttachments")


class GraphError(RuntimeError):
    pass


class GraphClient:
    def __init__(self, tenant_id: str | None = None, client_id: str | None = None,
                 client_secret: str | None = None):
        import msal
        self.tenant_id = tenant_id or config.GRAPH_TENANT_ID
        self.client_id = client_id or config.GRAPH_CLIENT_ID
        secret = client_secret or config.GRAPH_CLIENT_SECRET
        if not (self.tenant_id and self.client_id and secret):
            raise GraphError("Graph credentials missing: set GRAPH_TENANT_ID, GRAPH_CLIENT_ID, "
                             "GRAPH_CLIENT_SECRET in backend/.env")
        self.app = msal.ConfidentialClientApplication(
            self.client_id, authority=f"https://login.microsoftonline.com/{self.tenant_id}",
            client_credential=secret)
        self.session = requests.Session()

    # auth
    def _token(self) -> str:
        # MSAL caches the token in memory and refreshes it when it expires
        result = self.app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
        if "access_token" not in result:
            raise GraphError(f"Token error: {result.get('error')}: {result.get('error_description')}")
        return result["access_token"]

    def _request(self, method: str, url: str, **kw) -> requests.Response:
        headers = kw.pop("headers", {})
        headers["Authorization"] = f"Bearer {self._token()}"
        for attempt in range(4):
            resp = self.session.request(method, url, headers=headers, timeout=30, **kw)
            if resp.status_code in (429, 503, 504):            # throttled -> wait and retry
                time.sleep(int(resp.headers.get("Retry-After", 2 ** attempt)))
                continue
            if resp.status_code >= 400:
                raise GraphError(f"{method} {url} -> {resp.status_code}: {resp.text[:300]}")
            return resp
        raise GraphError(f"{method} {url} still throttled after retries")

    # mail
    def list_messages(self, mailbox: str, since_iso: str | None = None,
                      only_unread: bool = False, page_size: int = 50,
                      max_messages: int = 500) -> Iterator[dict]:
        filters = []
        if since_iso:
            filters.append(f"receivedDateTime ge {since_iso}")
        if only_unread:
            filters.append("isRead eq false")
        params = {"$select": SELECT, "$top": str(page_size), "$orderby": "receivedDateTime asc"}
        if filters:
            params["$filter"] = " and ".join(filters)
        url = f"{GRAPH}/users/{mailbox}/mailFolders/inbox/messages"
        headers = {"Prefer": 'outlook.body-content-type="text"'}
        count = 0
        while url:
            resp = self._request("GET", url, params=params, headers=dict(headers))
            data = resp.json()
            for msg in data.get("value", []):
                yield msg
                count += 1
                if count >= max_messages:
                    return
            url, params = data.get("@odata.nextLink"), None   # nextLink already has the query

    def attachment_names(self, mailbox: str, message_id: str) -> list[str]:
        resp = self._request("GET", f"{GRAPH}/users/{mailbox}/messages/{message_id}/attachments",
                             params={"$select": "name"})
        return [a.get("name", "") for a in resp.json().get("value", [])]

    def mark_read(self, mailbox: str, message_id: str) -> None:
        self._request("PATCH", f"{GRAPH}/users/{mailbox}/messages/{message_id}", json={"isRead": True})

    def delete_message(self, mailbox: str, message_id: str) -> None:
        self._request("DELETE", f"{GRAPH}/users/{mailbox}/messages/{message_id}")


def message_to_record(msg: dict, mailbox: str) -> dict:
    """Convert a Graph message to our email record."""
    sender = (msg.get("from") or {}).get("emailAddress", {})

    def addrs(key):
        return [r.get("emailAddress", {}).get("address", "") for r in msg.get(key, []) or []]

    unique = (msg.get("uniqueBody") or {}).get("content") or ""
    body = (msg.get("body") or {}).get("content") or ""
    return {
        "source": "graph",
        "mailbox": mailbox,
        "graph_id": msg["id"],
        "internet_message_id": msg.get("internetMessageId"),
        "conversation_id": msg.get("conversationId"),
        "subject": msg.get("subject") or "",
        "sender_name": sender.get("name", ""),
        "sender_email": (sender.get("address") or "").lower(),
        "to": addrs("toRecipients"),
        "cc": addrs("ccRecipients"),
        "received_at": msg.get("receivedDateTime"),
        "body": body,
        "unique_body": unique,
        "has_attachments": bool(msg.get("hasAttachments")),
        "attachments": [],
    }
