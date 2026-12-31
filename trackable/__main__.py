import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from trackable.database.connection import connect, initialize
from trackable.errors import ServiceError
from trackable.pipelines.ingestion import import_demo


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
        ("disconnect", "accounts.db", "Remove local Gmail credentials for this database"),
    ):
        command = commands.add_parser(name, help=description)
        command.add_argument("--db", type=Path, default=root / "Accounts Trackable" / filename,
                             help="SQLite file (default: %(default)s)")
        if name in ("connect", "scan"):
            command.add_argument("--client", type=Path,
                                 default=root / "Accounts Trackable" / "client_secret.json",
                                 help="Desktop OAuth JSON (default: %(default)s)")
        if name == "scan":
            command.add_argument("--limit", type=int, default=500, help="Total messages including resumed pages (default 500)")
            command.add_argument("--batch-size", type=int, default=100, help="Messages per checkpoint (1-500)")
            command.add_argument("--restart", action="store_true", help="Cancel any unfinished scan and list again")

    args = parser.parse_args()
    try:
        counts = None
        # Keep the offline commands usable without Google or keyring installed.
        if args.command in ("connect", "scan", "disconnect"):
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
            elif args.command in ("connect", "scan"):
                counts = execute(conn, args)
        if counts is not None:
            for key, value in counts.items():
                print(f"{key.capitalize()}: {value}")
        print(f"Accounts Trackable database ready: {args.db}")
    except ImportError:
        parser.exit(1, "Install Gmail dependencies with python -m pip install -r requirements.txt\n")
    except KeyboardInterrupt:
        parser.exit(130, "Interrupted. Rerun an unfinished scan to resume from its last checkpoint.\n")
    except (sqlite3.Error, OSError, ValueError, ServiceError) as exc:
        parser.exit(1, f"Accounts Trackable: {exc}\n")


if __name__ == "__main__":
    main()
