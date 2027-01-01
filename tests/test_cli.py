import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from trackable.__main__ import main


class CommandTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "demo data.db"
        self.run_command("init")

    def run_command(self, command, *, success=True, defaults=False):
        options = [] if defaults else ["--db", str(self.path)]
        result = subprocess.run(
            [sys.executable, "-m", "trackable", command, *options],
            env={**os.environ, "LOCALAPPDATA": str(self.path.parent)},
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode == 0, success, result)
        return result.stdout + result.stderr

    def test_default_demo_is_isolated_from_accounts(self):
        self.run_command("init", defaults=True)
        self.run_command("import-demo", defaults=True)
        root = self.path.parent / "Accounts Trackable"
        for filename, count in (("accounts.db", 0), ("demo.db", 2)):
            with closing(sqlite3.connect(root / filename)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM email_messages").fetchone()[0], count)

    def test_demo_counts_and_replay(self):
        for inserted, skipped in [(2, 1), (0, 3)]:
            output = self.run_command("import-demo").lower()
            for label, value in (("fetched", 4), ("inserted", inserted),
                                 ("skipped", skipped), ("failed", 1)):
                self.assertRegex(output, rf"\b{label}\D*{value}\b")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM email_messages").fetchone()[0], 2)
            scans = db.execute(
                "SELECT status, fetched_count, inserted_count, skipped_count, failed_count "
                "FROM scan_runs ORDER BY scan_id"
            ).fetchall()
            self.assertEqual(scans, [("completed", 4, 2, 1, 1), ("completed", 4, 0, 3, 1)])

    def test_status_and_confirmed_deletion_require_no_live_credentials(self):
        self.run_command("import-demo")
        # Stay in-process so the vault mock covers every credential lookup.
        with patch("trackable.auth.vault") as vault, patch.object(sys, "stderr", StringIO()):
            args = ["trackable", "delete-data", "--db", str(self.path)]
            with patch.object(sys, "argv", args), self.assertRaises(SystemExit):
                main()
            vault.return_value = "still-connected"
            with patch.object(sys, "argv", args + ["--yes"]), self.assertRaises(SystemExit):
                main()
            with patch.object(sys, "argv", ["trackable", "status", "--db", str(self.path)]), \
                    patch.object(sys, "stdout", StringIO()) as output:
                main()
            self.assertIn("Messages: 2", output.getvalue())
            self.assertIn("Last sync:", output.getvalue())
            vault.return_value = None
            with patch.object(sys, "argv", args + ["--yes"]):
                main()
        if self.path.exists():
            with closing(sqlite3.connect(self.path)) as db:
                for table in ("mailboxes", "scan_runs", "email_messages"):
                    self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_demo_refuses_another_mailbox_without_exposing_it(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO mailboxes(email_address) VALUES ('private@example.org')")
            db.commit()
            output = self.run_command("import-demo", success=False)
            self.assertNotIn("private@example.org", output)
            self.assertNotIn("Traceback", output)
            self.assertEqual(db.execute("SELECT count(*) FROM scan_runs").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM email_messages").fetchone()[0], 0)
