"""Reduce Gmail metadata to the fields retained by Accounts Trackable."""

import re
from email import policy
from email.errors import MessageError
from email.parser import HeaderParser


def _sender_domain(payload):
    if not isinstance(payload, dict):
        return None
    headers = payload.get("headers")
    if not isinstance(headers, list):
        return None
    values = [
        header.get("value") for header in headers
        if isinstance(header, dict) and str(header.get("name")).lower() == "from"
    ]
    # Multiple From headers or addresses make the sender ambiguous.
    if len(values) != 1 or not isinstance(values[0], str):
        return None
    value = values[0]
    # A line break could introduce another header when we reconstruct the From field.
    if "\n" in value or "\r" in value:
        return None
    try:
        sender = HeaderParser(policy=policy.default).parsestr("From: " + value)["From"]
        if sender.defects or len(sender.addresses) != 1:
            return None
        domain = sender.addresses[0].domain.lower()
    except (MessageError, ValueError, IndexError):
        return None
    # Keep subdomains intact for later service matching. The sender is unverified.
    labels = domain.split(".")
    if len(domain) > 253 or len(labels) < 2:
        return None
    if all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels):
        return domain
    return None


def validate_message(message: dict) -> tuple[str, str | None, int] | None:
    """Reject unusable IDs or timestamps, retaining missing senders as NULL."""
    if not isinstance(message, dict):
        return None
    message_id = message.get("id")
    date = message.get("internalDate")
    if not isinstance(message_id, str) or not re.fullmatch(r"\S+", message_id):
        return None
    # Gmail supplies milliseconds as text. SQLite INTEGER accepts signed 64-bit values.
    if not isinstance(date, str) or not re.fullmatch(r"[0-9]{1,19}", date):
        return None
    milliseconds = int(date)
    if milliseconds > 2**63 - 1:
        return None
    return message_id, _sender_domain(message.get("payload")), milliseconds
