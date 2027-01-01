"""Open and initialise a local Accounts Trackable database."""

import sqlite3
from pathlib import Path


def connect(path: str | Path) -> sqlite3.Connection:
    """Create parent directories if needed. The caller closes the connection."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    # SQLite applies foreign key enforcement separately to each connection.
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialize(conn: sqlite3.Connection) -> None:
    """Install schema v1 on an empty database without replacing existing data."""
    # executescript() can commit pending writes before running the schema.
    if conn.in_transaction:
        raise ValueError("Initialisation requires a connection without pending changes.")

    version = conn.execute("PRAGMA user_version").fetchone()[0]
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
        )
    }
    if version == 1 and tables == {"mailboxes", "email_messages", "scan_runs"}:
        return
    if version != 0 or tables:
        raise ValueError("Unsupported Accounts Trackable database schema.")

    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with conn:
        conn.executescript(schema)
