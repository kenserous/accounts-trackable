import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from trackable.database.connection import connect, initialize
from trackable.database.repository import import_batch


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "nested" / "test.db"
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)

    def test_reinitialisation_preserves_data_and_enforces_foreign_keys(self):
        import_batch(self.db, "demo@example.org", [("abc", None, 0)])
        initialize(self.db)
        other = connect(self.path)
        self.addCleanup(other.close)
        self.assertEqual(other.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertEqual(other.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(other.execute("SELECT count(*) FROM email_messages").fetchone()[0], 1)
        other.execute("DELETE FROM mailboxes")
        for table in ("email_messages", "scan_runs"):
            self.assertEqual(other.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_database_rejects_second_mailbox_duplicate_message_and_overlapping_scans(self):
        import_batch(self.db, "demo@example.org", [("abc", None, 0)])
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO mailboxes(email_address) VALUES ('other@example.org')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "INSERT INTO email_messages(mailbox_id, gmail_message_id, received_at_ms) "
                "VALUES (1, 'abc', 1)"
            )
        insert = "INSERT INTO scan_runs(mailbox_id, scan_type, status) VALUES (1, 'initial', ?)"
        self.db.execute(insert, ("paused",))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(insert, ("running",))

    def test_interruption_rolls_back_batch_and_allows_retry(self):
        def interrupted():
            yield ("abc", "example.org", 1)
            raise RuntimeError("synthetic interruption")

        with self.assertRaisesRegex(RuntimeError, "synthetic interruption"):
            import_batch(self.db, "demo@example.org", interrupted())
        self.assertEqual(self.db.execute("SELECT count(*) FROM email_messages").fetchone()[0], 0)
        result = import_batch(self.db, "demo@example.org", [("abc", "example.org", 1)])
        self.assertEqual(result["inserted"], 1)

    def test_future_schema_is_not_downgraded(self):
        self.db.execute("PRAGMA user_version = 2")
        with self.assertRaises(ValueError):
            initialize(self.db)
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 2)
