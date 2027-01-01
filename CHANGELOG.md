# Accounts Trackable changelog

## v0.1

- Added a local Windows command-line importer with a single-mailbox SQLite database and a separate synthetic demo.
- Added Gmail metadata access through desktop OAuth with refresh tokens in Windows Credential Manager.
- Added bounded scans with duplicate prevention, page checkpoints and interruption recovery.
- Added on-demand incremental sync, optional whole-mailbox recovery for expired history and a read-only status summary.
- Added separate commands for removing credentials and deleting SQLite records. The manual browser directory remains independent.

An initial Gmail scan was checked live. Two live syncs completed successfully with no changes using an in-memory database copy. Tests for new message history and recovery used simulated responses. See the [setup and test instructions](README.md).
