"""
Microsoft Graph mail client (OAuth 2.0 client credentials, through MSAL).

The Azure AD app needs the application permissions Mail.Read (fetch) and
Mail.ReadWrite (mark as read / delete), with admin consent.
"""

from __future__ import annotations

import time
from typing import Iterator

import requests

from backend import config

GRAPH_URL = "https://graph.microsoft.com/v1.0"
MESSAGE_FIELDS = ("id,internetMessageId,conversationId,subject,from,toRecipients,ccRecipients,"
                  "receivedDateTime,body,uniqueBody,isRead,hasAttachments")


class GraphError(RuntimeError):
    """Graph refused or failed the request. The API answers 502."""


class GraphClient:
    def __init__(self):
        import msal
        if not config.GRAPH_CONFIGURED:
            raise GraphError("Graph credentials missing: set GRAPH_TENANT_ID, GRAPH_CLIENT_ID, "
                             "GRAPH_CLIENT_SECRET in backend/.env")
        self.app = msal.ConfidentialClientApplication(
            config.GRAPH_CLIENT_ID, authority=f"https://login.microsoftonline.com/{config.GRAPH_TENANT_ID}",
            client_credential=config.GRAPH_CLIENT_SECRET)
        self.session = requests.Session()

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        token = self.app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
        if "access_token" not in token:               # MSAL caches the token and renews it when expired
            raise GraphError(f"Token error: {token.get('error')}: {token.get('error_description')}")
        headers = {**kwargs.pop("headers", {}), "Authorization": f"Bearer {token['access_token']}"}
        for attempt in range(4):
            resp = self.session.request(method, url, headers=headers, timeout=30, **kwargs)
            if resp.status_code in (429, 503, 504):     # throttled: wait, then try again
                time.sleep(int(resp.headers.get("Retry-After", 2 ** attempt)))
                continue
            if resp.status_code >= 400:
                raise GraphError(f"{method} {url} -> {resp.status_code}: {resp.text[:300]}")
            return resp
        raise GraphError(f"{method} {url} still throttled after retries")

    def list_messages(self, mailbox: str, since_iso: str | None = None, only_unread: bool = False,
                      page_size: int = 50, max_messages: int = 500) -> Iterator[dict]:
        """Inbox messages, oldest first, already converted to our email record format."""
        filters = []
        if since_iso:
            filters.append(f"receivedDateTime ge {since_iso}")
        if only_unread:
            filters.append("isRead eq false")
        params = {"$select": MESSAGE_FIELDS, "$top": str(page_size), "$orderby": "receivedDateTime asc"}
        if filters:
            params["$filter"] = " and ".join(filters)
        url = f"{GRAPH_URL}/users/{mailbox}/mailFolders/inbox/messages"
        count = 0
        while url:
            data = self._request("GET", url, params=params,
                                 headers={"Prefer": 'outlook.body-content-type="text"'}).json()
            for msg in data.get("value", []):
                sender = (msg.get("from") or {}).get("emailAddress", {})
                yield {
                    "source": "graph",
                    "mailbox": mailbox,
                    "graph_id": msg["id"],
                    "internet_message_id": msg.get("internetMessageId"),
                    "conversation_id": msg.get("conversationId"),
                    "subject": msg.get("subject") or "",
                    "sender_name": sender.get("name", ""),
                    "sender_email": (sender.get("address") or "").lower(),
                    "to": [r.get("emailAddress", {}).get("address", "") for r in msg.get("toRecipients") or []],
                    "cc": [r.get("emailAddress", {}).get("address", "") for r in msg.get("ccRecipients") or []],
                    "received_at": msg.get("receivedDateTime"),
                    "body": (msg.get("body") or {}).get("content") or "",
                    "unique_body": (msg.get("uniqueBody") or {}).get("content") or "",
                    "has_attachments": bool(msg.get("hasAttachments")),
                    "attachments": [],
                }
                count += 1
                if count >= max_messages:
                    return
            url, params = data.get("@odata.nextLink"), None       # nextLink already holds the query

    def attachment_names(self, mailbox: str, message_id: str) -> list[str]:
        resp = self._request("GET", f"{GRAPH_URL}/users/{mailbox}/messages/{message_id}/attachments",
                             params={"$select": "name"})
        return [a.get("name", "") for a in resp.json().get("value", [])]

    def mark_read(self, mailbox: str, message_id: str) -> None:
        self._request("PATCH", f"{GRAPH_URL}/users/{mailbox}/messages/{message_id}", json={"isRead": True})

    def delete_message(self, mailbox: str, message_id: str) -> None:
        self._request("DELETE", f"{GRAPH_URL}/users/{mailbox}/messages/{message_id}")
