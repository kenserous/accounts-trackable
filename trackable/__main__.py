import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from trackable.database.connection import connect, initialize
from trackable.errors import ServiceError, SignInCancelled
from trackable.pipelines.ingestion import import_demo


def show_status(path):
    # Read-only mode also prevents a typo in --db from creating an empty database.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        count, domains = db.execute(
            "SELECT count(*), count(DISTINCT sender_domain) FROM email_messages"
        ).fetchone()
        print(f"Messages: {count}\nUnique domains: {domains}")
        last = db.execute("SELECT last_successful_sync_at FROM mailboxes").fetchone()
        print("Last sync:", last[0] + " UTC" if last and last[0] else "never")
        latest = db.execute(
            "SELECT scan_type,status,fetched_count,inserted_count,skipped_count,failed_count "
            "FROM scan_runs ORDER BY scan_id DESC LIMIT 1"
        ).fetchone()
        if latest:
            print("Latest run: {} {} ({} fetched, {} inserted, {} skipped, {} failed)".format(*latest))


def delete_data(conn, path):
    from trackable.auth import credential_key, vault
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if vault("read", credential_key(path)):
            raise ServiceError("Run disconnect for this database before deleting local records.")
        # Both message metadata and scan checkpoints cascade from the mailbox.
        conn.execute("DELETE FROM mailboxes")
    print("Local mailbox, messages and scan records deleted.")


def main():
    parser = argparse.ArgumentParser(prog="python -m trackable", description="Accounts Trackable")
    commands = parser.add_subparsers(dest="command", required=True)
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    # Each database holds one mailbox. Keep the demo from claiming the user's slot.
    for name, filename, description in (
        ("init", "accounts.db", "Initialise the local database"),
        ("import-demo", "demo.db", "Import synthetic messages into a separate demo database"),
        ("connect", "accounts.db", "Authorise Gmail metadata access in your browser"),
        ("scan", "accounts.db", "Import a bounded batch or resume an interrupted scan"),
        ("sync", "accounts.db", "Import Gmail additions since the last checkpoint"),
        ("status", "accounts.db", "Show local counts and scan progress without contacting Gmail"),
        ("delete-data", "accounts.db", "Clear local records after disconnecting Gmail"),
        ("disconnect", "accounts.db", "Remove local Gmail credentials for this database"),
    ):
        command = commands.add_parser(name, help=description)
        command.add_argument("--db", type=Path, default=root / "Accounts Trackable" / filename,
                             help="SQLite file (default: %(default)s)")
        if name in ("connect", "scan", "sync"):
            command.add_argument("--client", type=Path,
                                 default=root / "Accounts Trackable" / "client_secret.json",
                                 help="Desktop OAuth JSON (default: %(default)s)")
        if name == "scan":
            command.add_argument("--limit", type=int, default=500, help="Total messages including resumed pages (default 500)")
        if name == "sync":
            command.add_argument("--full-recovery", action="store_true",
                                 help="Allow a whole mailbox listing if Gmail history expired")
        if name == "delete-data":
            command.add_argument("--yes", action="store_true", required=True, help="Confirm permanent local deletion")
        if name in ("scan", "sync"):
            command.add_argument("--batch-size", type=int, default=100, help="Records per checkpoint (1-500)")
            command.add_argument("--restart", action="store_true", help="Cancel any unfinished scan and list again")

    args = parser.parse_args()
    try:
        counts = None
        if args.command == "status":
            return show_status(args.db)
        if args.command == "delete-data" and not args.db.is_file():
            raise ValueError("Database does not exist.")
        # Keep the offline commands usable without Google or keyring installed.
        if args.command in ("connect", "scan", "sync", "disconnect"):
            from trackable.auth import execute
            if args.command == "disconnect":
                execute(None, args)
                return
        # SQLite's connection context manages transactions but leaves the file open.
        with closing(connect(args.db)) as conn:
            initialize(conn)
            if args.command == "import-demo":
                counts = import_demo(conn)
                print("Offline demo includes one deliberately malformed message.")
            elif args.command == "delete-data":
                return delete_data(conn, args.db)
            elif args.command in ("connect", "scan", "sync"):
                counts = execute(conn, args)
                if args.command == "sync" and conn.execute(
                    "SELECT scan_type FROM scan_runs ORDER BY scan_id DESC LIMIT 1"
                ).fetchone() == ("recovery",):
                    print("Recovery complete. Run sync again to collect changes during recovery.")
        if counts is not None:
            for key, value in counts.items():
                print(f"{key.capitalize()}: {value}")
        print(f"Accounts Trackable database ready: {args.db}")
    except ImportError:
        parser.exit(1, "Install Gmail dependencies with python -m pip install -r requirements.txt\n")
    except SignInCancelled as exc:
        parser.exit(130, f"{exc}\n")
    except KeyboardInterrupt:
        # Only imports have a checkpoint. A cancelled sign-in starts fresh.
        if args.command == "connect":
            parser.exit(130, "Gmail sign-in cancelled. You can close the browser tab.\n")
        if args.command in ("scan", "sync"):
            parser.exit(130, "Interrupted. Rerun the command to resume from the last checkpoint.\n")
        parser.exit(130, "Interrupted.\n")
    except (sqlite3.Error, OSError, ValueError, ServiceError) as exc:
        parser.exit(1, f"Accounts Trackable: {exc}\n")


if __name__ == "__main__":
    main()
