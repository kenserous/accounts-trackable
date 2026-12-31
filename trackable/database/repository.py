"""Write validated metadata and the matching scan summary together."""

import sqlite3
from collections.abc import Iterable


def ensure_mailbox(conn: sqlite3.Connection, email: str) -> None:
    """Claim or verify the mailbox slot within the caller's transaction."""
    if not isinstance(email, str) or not email.strip():
        raise ValueError("A mailbox address is required.")
    conn.execute(
        """INSERT INTO mailboxes (mailbox_id, email_address) VALUES (1, ?)
           ON CONFLICT(mailbox_id) DO NOTHING""",
        (email,),
    )
    if not conn.execute(
        "SELECT 1 FROM mailboxes WHERE mailbox_id = 1 AND email_address = ?",
        (email,),
    ).fetchone():
        raise ValueError("This database belongs to a different mailbox.")


def insert_message(conn: sqlite3.Connection, message: tuple[str, str | None, int]) -> bool:
    """Return False only for a duplicate Gmail ID in this mailbox."""
    result = conn.execute(
        """INSERT INTO email_messages (
               mailbox_id, gmail_message_id, sender_domain, received_at_ms
           ) VALUES (1, ?, ?, ?)
           ON CONFLICT(mailbox_id, gmail_message_id) DO NOTHING""",
        message,
    )
    return bool(result.rowcount)


def import_batch(
    conn: sqlite3.Connection,
    email: str,
    messages: Iterable[tuple[str, str | None, int] | None],
) -> dict[str, int]:
    """Import one offline batch. Each None represents a rejected input record."""
    counts = dict(fetched=0, inserted=0, skipped=0, failed=0)
    # An interrupted batch rolls back both its messages and its scan record.
    with conn:
        ensure_mailbox(conn, email)

        scan_id = conn.execute(
            """INSERT INTO scan_runs (mailbox_id, scan_type, status)
               VALUES (1, 'initial', 'running')"""
        ).lastrowid
        for message in messages:
            counts["fetched"] += 1
            if message is None:
                counts["failed"] += 1
                continue
            counts["inserted" if insert_message(conn, message) else "skipped"] += 1

        conn.execute(
            """UPDATE scan_runs
               SET status = 'completed', finished_at = CURRENT_TIMESTAMP,
                   fetched_count = :fetched, inserted_count = :inserted,
                   skipped_count = :skipped, failed_count = :failed
               WHERE scan_id = :scan_id""",
            {**counts, "scan_id": scan_id},
        )
    return counts
