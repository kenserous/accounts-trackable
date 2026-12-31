"""Bounded Gmail metadata scans with durable page checkpoints."""

from trackable.database.repository import insert_message
from trackable.errors import InvalidPageToken, ServiceError
from trackable.pipelines.validation import validate_message


def _start(conn, email, history, limit, restart, expired_checkpoint=None):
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
                      skipped_count, failed_count FROM scan_runs
               WHERE mailbox_id = 1 AND status IN ('running', 'paused')"""
        ).fetchone()
        if expired_checkpoint is not None and (
            not active or tuple(active[:3]) != expired_checkpoint
        ):
            raise ValueError("Another scan changed the checkpoint.")
        if active and not restart:
            scan_id, token, fetched, inserted, skipped, failed = active
            if fetched >= limit:
                raise ValueError("Raise the scan limit above the saved count or restart.")
            conn.execute("UPDATE scan_runs SET status = 'running' WHERE scan_id = ?", (scan_id,))
            return scan_id, token, dict(fetched=fetched, inserted=inserted,
                                        skipped=skipped, failed=failed)
        if active:
            conn.execute(
                """UPDATE scan_runs SET status = 'cancelled', next_page_token = NULL,
                          finished_at = CURRENT_TIMESTAMP WHERE scan_id = ?""", (active[0],)
            )
        # Keep this baseline for a later catch-up. A bounded listing alone
        # does not establish that the mailbox has been fully synchronised.
        scan_id = conn.execute(
            """INSERT INTO scan_runs (mailbox_id, scan_type, status, start_history_id)
               VALUES (1, 'initial', 'running', ?)""", (history,)
        ).lastrowid
        return scan_id, None, dict(fetched=0, inserted=0, skipped=0, failed=0)


def _save_page(conn, scan_id, token, next_token, counts, messages):
    with conn:
        # Another process may have resumed or restarted this scan while we
        # fetched metadata. Claim the unchanged checkpoint before any inserts.
        claimed = conn.execute(
            """UPDATE scan_runs SET next_page_token = ?
               WHERE scan_id = ? AND status = 'running'
                 AND next_page_token IS ? AND fetched_count = ?""",
            (next_token, scan_id, token, counts["fetched"]),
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
        return updated


def run_scan(conn, client, limit=500, batch_size=100, restart=False):
    """Resume up to a total limit, counting duplicates and invalid records."""
    if type(limit) is not int or limit <= 0:
        raise ValueError("The scan limit must be a positive integer.")
    if type(batch_size) is not int or not 1 <= batch_size <= 500:
        raise ValueError("The batch size must be between 1 and 500.")
    email, history = client.profile()
    scan_id, token, counts = _start(conn, email, history, limit, restart)
    recovered = False
    try:
        while True:
            size = min(batch_size, limit - counts["fetched"])
            try:
                ids, next_token = client.list_page(token, size)
            except InvalidPageToken:
                if token is None or recovered:
                    raise
                # Replay from the start once. Existing messages remain deduplicated.
                scan_id, token, counts = _start(
                    conn, email, history, limit, restart=True,
                    expired_checkpoint=(scan_id, token, counts["fetched"]),
                )
                recovered = True
                continue
            if len(ids) > size or (next_token and next_token == token):
                raise ServiceError("Invalid Gmail listing page.")
            messages = [(item, client.get_message(item)) for item in ids]
            if counts["fetched"] + len(ids) >= limit or not next_token:
                next_token = None
            counts = _save_page(conn, scan_id, token, next_token, counts, messages)
            if next_token is None:
                return counts
            token = next_token
    except (Exception, KeyboardInterrupt):
        with conn:
            conn.execute(
                """UPDATE scan_runs SET status = 'paused'
                   WHERE scan_id = ? AND status = 'running'
                     AND next_page_token IS ? AND fetched_count = ?""",
                (scan_id, token, counts["fetched"]),
            )
        raise
