"""Gmail metadata imports and incremental sync with durable page checkpoints."""

import secrets

from trackable.database.repository import insert_message
from trackable.errors import ExpiredHistory, InvalidPageToken, ServiceError
from trackable.pipelines.validation import validate_message


def _start(conn, email, history, limit, restart, expired_checkpoint=None, recovery=False):
    with conn:
        # Lock before checking ownership so a stale scan cannot recreate a
        # disconnected mailbox or replace a different mailbox's checkpoint.
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute(
            "SELECT 1 FROM mailboxes WHERE mailbox_id = 1 AND email_address = ?",
            (email,),
        ).fetchone():
            raise ValueError("Connect the matching Gmail mailbox before scanning.")
        active = conn.execute(
            """SELECT scan_id, next_page_token, fetched_count, inserted_count,
                      skipped_count, failed_count, scan_type, start_history_id FROM scan_runs
               WHERE mailbox_id = 1 AND status IN ('running', 'paused')"""
        ).fetchone()
        if expired_checkpoint is not None and (
            not active or tuple(active[:3]) != expired_checkpoint
        ):
            raise ValueError("Another scan changed the checkpoint.")
        if active and (active[6] == "initial") != (limit is not None):
            raise ValueError("Finish the active scan or sync with its original command.")
        if active and not restart:
            scan_id, token, fetched, inserted, skipped, failed, mode, start = active
            if limit is not None and fetched >= limit:
                raise ValueError("Raise the scan limit above the saved count or restart.")
            conn.execute("UPDATE scan_runs SET status = 'running' WHERE scan_id = ?", (scan_id,))
            return scan_id, token, mode, start, dict(
                fetched=fetched, inserted=inserted, skipped=skipped, failed=failed
            )
        if active:
            conn.execute(
                """UPDATE scan_runs SET status = 'cancelled', next_page_token = NULL,
                          finished_at = CURRENT_TIMESTAMP WHERE scan_id = ?""", (active[0],)
            )
        # Both listing modes capture the profile before listing so additions
        # during the listing remain visible to the next history request.
        mode = "initial"
        if limit is None:
            if recovery or (active and active[6] == "recovery"):
                mode = "recovery"
            else:
                mode = "incremental"
                # Repeating an initial scan must not hide changes since the first.
                history = conn.execute(
                    """SELECT COALESCE(history_id, (
                           SELECT start_history_id FROM scan_runs
                           WHERE mailbox_id = 1 AND scan_type = 'initial'
                             AND status = 'completed' AND start_history_id IS NOT NULL
                           ORDER BY scan_id LIMIT 1
                       )) FROM mailboxes WHERE mailbox_id = 1"""
                ).fetchone()[0]
                if not history:
                    raise ValueError("Complete an initial scan before syncing.")
        # Cascading deletion can reset SQLite's row IDs while an old request
        # is still in flight. Seed a fresh ID and preserve chronological order.
        previous = conn.execute("SELECT COALESCE(MAX(scan_id), 0) FROM scan_runs").fetchone()[0]
        scan_id = previous + 1 if previous else secrets.randbits(62) + 1
        conn.execute(
            """INSERT INTO scan_runs (scan_id, mailbox_id, scan_type, status, start_history_id)
               VALUES (?, 1, ?, 'running', ?)""", (scan_id, mode, history)
        )
        return scan_id, None, mode, history, dict(fetched=0, inserted=0, skipped=0, failed=0)


def _save_page(conn, email, scan_id, token, next_token, counts, messages, sync, cursor):
    with conn:
        # Another process may have resumed or restarted this scan while we
        # fetched metadata. Claim the unchanged checkpoint before any inserts.
        claimed = conn.execute(
            """UPDATE scan_runs SET next_page_token = ?
               WHERE scan_id = ? AND status = 'running'
                 AND next_page_token IS ? AND fetched_count = ?
                 AND mailbox_id IN (SELECT mailbox_id FROM mailboxes WHERE email_address = ?)""",
            (next_token, scan_id, token, counts["fetched"], email),
        )
        if not claimed.rowcount:
            raise ValueError("Another scan changed the checkpoint.")
        updated = counts.copy()
        for message_id, raw in messages:
            updated["fetched"] += 1
            if raw is None:
                # Gmail may delete a message between listing and retrieval.
                updated["skipped"] += 1
                continue
            message = validate_message(raw)
            if message is None or message[0] != message_id:
                if sync:
                    raise ServiceError("Invalid Gmail metadata. Sync paused before this page.")
                updated["failed"] += 1
            elif insert_message(conn, message):
                updated["inserted"] += 1
            else:
                updated["skipped"] += 1
        conn.execute(
            """UPDATE scan_runs SET fetched_count = :fetched, inserted_count = :inserted,
                      skipped_count = :skipped, failed_count = :failed,
                      status = CASE WHEN next_page_token IS NULL THEN 'completed' ELSE 'running' END,
                      finished_at = CASE WHEN next_page_token IS NULL THEN CURRENT_TIMESTAMP END
               WHERE scan_id = :scan_id""", {**updated, "scan_id": scan_id}
        )
        # The cursor and final page must commit together, including empty pages.
        if sync and next_token is None:
            if not isinstance(cursor, str) or not cursor.strip():
                raise ServiceError("Missing Gmail history cursor.")
            conn.execute(
                """UPDATE mailboxes SET history_id = ?, last_successful_sync_at = CURRENT_TIMESTAMP
                   WHERE mailbox_id = 1""", (cursor,)
            )
        return updated


def run_scan(conn, client, limit=500, batch_size=100, restart=False):
    """Resume up to a total limit, counting duplicates and invalid records."""
    if type(limit) is not int or limit <= 0:
        raise ValueError("The scan limit must be a positive integer.")
    return _run(conn, client, limit, batch_size, restart)


def run_sync(conn, client, batch_size=100, restart=False):
    """Import additions since the last cursor, listing all messages if it expired."""
    return _run(conn, client, None, batch_size, restart)


def _run(conn, client, limit, batch_size, restart):
    if type(batch_size) is not int or not 1 <= batch_size <= 500:
        raise ValueError("The batch size must be between 1 and 500.")
    email, history = client.profile()
    scan_id, token, mode, start, counts = _start(conn, email, history, limit, restart)
    recovered = False
    try:
        while True:
            size = batch_size if limit is None else min(batch_size, limit - counts["fetched"])
            try:
                if mode == "incremental":
                    ids, next_token, cursor = client.history_page(start, token, size)
                else:
                    ids, next_token = client.list_page(token, size)
                    cursor = start
            except (ExpiredHistory, InvalidPageToken) as exc:
                expired = isinstance(exc, ExpiredHistory)
                if expired and mode != "incremental":
                    raise
                if not expired and (token is None or recovered):
                    raise
                # A rejected continuation can be replayed once. An expired
                # history baseline instead requires a full, unbounded listing.
                scan_id, token, mode, start, counts = _start(
                    conn, email, history, limit, restart=True,
                    expired_checkpoint=(scan_id, token, counts["fetched"]), recovery=expired,
                )
                recovered = not expired
                continue
            # History pages count changes, each of which can add multiple messages.
            if (mode != "incremental" and len(ids) > size) or (next_token and next_token == token):
                raise ServiceError("Invalid Gmail listing page.")
            messages = [(item, client.get_message(item)) for item in ids]
            if (limit is not None and counts["fetched"] + len(ids) >= limit) or not next_token:
                next_token = None
            counts = _save_page(conn, email, scan_id, token, next_token, counts, messages,
                                limit is None, cursor)
            if next_token is None:
                return counts
            token = next_token
    except (Exception, KeyboardInterrupt):
        with conn:
            conn.execute(
                """UPDATE scan_runs SET status = 'paused'
                   WHERE scan_id = ? AND status = 'running'
                     AND next_page_token IS ? AND fetched_count = ?
                     AND mailbox_id IN (SELECT mailbox_id FROM mailboxes WHERE email_address = ?)""",
                (scan_id, token, counts["fetched"], email),
            )
        raise
