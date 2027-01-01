"""Small read-only Gmail adapter. Keep HTTP responses out of logs and SQLite."""

import random
import time
from urllib.parse import quote

from google.auth.exceptions import GoogleAuthError, RefreshError
from requests import RequestException

from trackable.errors import ExpiredHistory, InvalidPageToken, ServiceError


class Gmail:
    def __init__(self, session, *, allow_listing=True):
        self.session = session
        self.allow_listing = allow_listing

    def _get(self, endpoint, **params):
        url = "https://gmail.googleapis.com/gmail/v1/users/me/" + endpoint
        for attempt in range(4):
            try:
                response = self.session.get(url, params=params, timeout=20, allow_redirects=False)
            except RefreshError:
                raise ServiceError("Authorisation expired. Run python -m trackable connect.") from None
            except (GoogleAuthError, RequestException):
                response = None
            if response is not None:
                status = response.status_code
                if status == 200:
                    try:
                        data = response.json()
                    except ValueError:
                        data = None
                    if not isinstance(data, dict):
                        raise ServiceError("Invalid Gmail response.")
                    return data
                if status == 401:
                    raise ServiceError("Run python -m trackable connect to reconnect Gmail.")
                if status == 400 and params.get("pageToken"):
                    raise InvalidPageToken("Gmail rejected the saved page token.")
                if status == 404 and endpoint == "history":
                    raise ExpiredHistory("Gmail history expired.")
                if status == 404 and endpoint.startswith("messages/"):
                    # A message may disappear between listing and retrieval.
                    return None
                if status != 429 and not 500 <= status < 600:
                    raise ServiceError(f"Gmail request failed (HTTP {status}). Check API access.")
            # Retry only idempotent reads, with jitter to spread simultaneous retries.
            if attempt < 3:
                time.sleep(2**attempt + random.random())
        raise ServiceError("Gmail unavailable. Retry the scan later.")

    def profile(self):
        data = self._get("profile", fields="emailAddress,historyId")
        email, history = data.get("emailAddress"), data.get("historyId")
        if not isinstance(email, str) or "@" not in email or not isinstance(history, str) or not history:
            raise ServiceError("Incomplete Gmail profile.")
        return email, history

    def history_page(self, start_history_id, page_token, size):
        # A history record can contain several additions, including repeated IDs.
        data = self._get("history", historyTypes="messageAdded", startHistoryId=start_history_id,
                         pageToken=page_token, maxResults=size,
                         fields="history(messagesAdded(message(id))),nextPageToken,historyId")
        cursor = data.get("historyId")
        token = data.get("nextPageToken")
        records = data.get("history", [])
        if (not isinstance(cursor, str) or not cursor or not isinstance(records, list)
                or (token is not None and (not isinstance(token, str) or not token))):
            raise ServiceError("Invalid Gmail history page.")
        ids = {}
        for record in records:
            additions = record.get("messagesAdded") if isinstance(record, dict) else None
            if not isinstance(additions, list) or not additions:
                raise ServiceError("Incomplete Gmail history record.")
            for addition in additions:
                message = addition.get("message") if isinstance(addition, dict) else None
                ident = message.get("id") if isinstance(message, dict) else None
                if not isinstance(ident, str) or not ident:
                    raise ServiceError("Missing Gmail history message identifier.")
                ids[ident] = None
        return list(ids), token, cursor

    def list_page(self, page_token, size):
        # Expiry must not silently expand a small initial import to the entire mailbox.
        if not self.allow_listing:
            raise ServiceError("History expired. To import the full mailbox, run sync --full-recovery.")
        data = self._get("messages", maxResults=size, pageToken=page_token,
                         fields="messages(id),nextPageToken")
        rows = data.get("messages", [])
        token = data.get("nextPageToken")
        if not isinstance(rows, list) or (token is not None and (not isinstance(token, str) or not token)):
            raise ServiceError("Invalid Gmail page.")
        ids = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                raise ServiceError("Missing Gmail message identifier.")
            ids.append(row["id"])
        return ids, token

    def get_message(self, message_id):
        # Limit both headers and response fields so snippets never enter the pipeline.
        data = self._get("messages/" + quote(message_id, safe=""), format="metadata",
                         metadataHeaders="From", fields="id,internalDate,payload(headers)")
        if data is not None and data.get("id") != message_id:
            raise ServiceError("Unexpected Gmail message identifier.")
        return data
