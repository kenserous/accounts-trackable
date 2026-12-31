PRAGMA foreign_keys = ON;

BEGIN IMMEDIATE;

CREATE TABLE mailboxes (
    mailbox_id INTEGER PRIMARY KEY CHECK (mailbox_id = 1),
    email_address TEXT NOT NULL COLLATE NOCASE UNIQUE
        CHECK (length(trim(email_address)) > 0),
    -- Keep Gmail's sync cursor opaque. Offline imports leave it unset.
    history_id TEXT,
    connected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_successful_sync_at TEXT
);

CREATE TABLE email_messages (
    message_id INTEGER PRIMARY KEY,
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes(mailbox_id) ON DELETE CASCADE,
    gmail_message_id TEXT NOT NULL CHECK (length(trim(gmail_message_id)) > 0),
    -- A missing or malformed sender can still yield a valid message.
    sender_domain TEXT,
    received_at_ms INTEGER NOT NULL
        CHECK (typeof(received_at_ms) = 'integer' AND received_at_ms >= 0),
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (mailbox_id, gmail_message_id)
);

CREATE TABLE scan_runs (
    scan_id INTEGER PRIMARY KEY,
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes(mailbox_id) ON DELETE CASCADE,
    scan_type TEXT NOT NULL CHECK (scan_type IN ('initial', 'incremental', 'recovery')),
    status TEXT NOT NULL CHECK (status IN (
        'running', 'paused', 'completed', 'failed', 'cancelled'
    )),
    start_history_id TEXT,
    next_page_token TEXT,
    fetched_count INTEGER NOT NULL DEFAULT 0 CHECK (fetched_count >= 0),
    inserted_count INTEGER NOT NULL DEFAULT 0 CHECK (inserted_count >= 0),
    skipped_count INTEGER NOT NULL DEFAULT 0 CHECK (skipped_count >= 0),
    failed_count INTEGER NOT NULL DEFAULT 0 CHECK (failed_count >= 0),
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    error_code TEXT,
    CHECK (fetched_count = inserted_count + skipped_count + failed_count)
);

CREATE INDEX idx_messages_mailbox_domain
    ON email_messages (mailbox_id, sender_domain);
CREATE INDEX idx_messages_mailbox_received
    ON email_messages (mailbox_id, received_at_ms);
CREATE INDEX idx_scans_mailbox_started
    ON scan_runs (mailbox_id, started_at);
-- Pausing a scan keeps its mailbox reserved so a second scan cannot start.
CREATE UNIQUE INDEX idx_one_active_scan
    ON scan_runs (mailbox_id) WHERE status IN ('running', 'paused');

PRAGMA user_version = 1;
COMMIT;
