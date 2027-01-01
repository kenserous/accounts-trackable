import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from trackable.database.connection import connect, initialize
from trackable.database.repository import ensure_mailbox
from trackable.errors import ExpiredHistory, InvalidPageToken, ServiceError
from trackable.pipelines.scan import run_scan, run_sync


class SyncTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.enterContext(closing(connect(root / "sync.db")))
        initialize(self.db)
        with self.db:
            ensure_mailbox(self.db, "owner@example.org")
        self.client = Mock(spec=["profile", "history_page", "list_page", "get_message"])
        self.client.profile.return_value = ("owner@example.org", "101")
        self.client.list_page.return_value = (["old"], None)
        self.client.get_message.side_effect = lambda mid: {"id": mid, "internalDate": "42"}
        run_scan(self.db, self.client)
        self.client.reset_mock()
        self.client.profile.return_value = ("owner@example.org", "250")

    def cursor(self):
        return self.db.execute("SELECT history_id FROM mailboxes").fetchone()[0]

    def test_first_sync_catches_messages_arriving_during_initial_scan(self):
        # A second historical scan must not erase the first scan's catch-up window.
        run_scan(self.db, self.client)
        self.client.history_page.return_value = (["old", "new"], None, "300")
        counts = run_sync(self.db, self.client)
        self.client.history_page.assert_called_once_with("101", None, 100)
        self.assertEqual(counts, dict(fetched=2, inserted=1, skipped=1, failed=0))
        self.assertEqual(self.cursor(), "300")

    def test_empty_history_advances_cursor_without_fetching_metadata(self):
        self.client.history_page.return_value = ([], None, "300")
        self.assertEqual(run_sync(self.db, self.client), dict(fetched=0, inserted=0, skipped=0, failed=0))
        self.client.get_message.assert_not_called()
        self.assertEqual(self.cursor(), "300")

    def test_retry_uses_checkpoint_without_advancing_cursor_past_failed_page(self):
        self.client.history_page.side_effect = [
            ([], None, "300"), (["a"], "next", "400"), (["b"], None, "500"),
        ]
        run_sync(self.db, self.client)
        self.client.get_message.side_effect = [
            {"id": "a", "internalDate": "1"}, ServiceError("offline"),
            {"id": "b", "internalDate": "2"},
        ]
        with self.assertRaises(ServiceError):
            run_sync(self.db, self.client)
        self.assertEqual(self.cursor(), "300")
        self.client.history_page.side_effect = None
        self.client.history_page.return_value = (["b"], None, "500")
        counts = run_sync(self.db, self.client)
        self.client.history_page.assert_called_with("300", "next", 100)
        self.assertEqual(counts["inserted"], 2)
        self.assertEqual(self.cursor(), "500")

    def test_malformed_metadata_preserves_cursor(self):
        self.client.history_page.return_value = (["bad"], None, "300")
        self.client.get_message.side_effect = [{"id": "bad"}]
        with self.assertRaises(ServiceError):
            run_sync(self.db, self.client)
        self.assertIsNone(self.cursor())

    def test_invalid_page_token_replays_history_without_duplicates(self):
        self.client.history_page.side_effect = [
            (["a"], "expired", "300"), InvalidPageToken("expired"),
            (["a", "b"], None, "400"),
        ]
        run_sync(self.db, self.client)
        self.client.history_page.assert_called_with("101", None, 100)
        self.assertEqual(self.db.execute("SELECT count(*) FROM email_messages").fetchone()[0], 3)
        self.assertEqual(self.cursor(), "400")

    def test_expired_history_recovers_all_pages_and_retains_recovery_baseline(self):
        self.client.history_page.side_effect = [ExpiredHistory("expired")]
        self.client.list_page.side_effect = [
            (["old"], "next"), ServiceError("offline"), (["new"], None),
        ]
        with self.assertRaises(ServiceError):
            run_sync(self.db, self.client, batch_size=1)
        self.assertIsNone(self.cursor())
        # A later profile cannot move the recovery baseline past messages in flight.
        self.client.profile.return_value = ("owner@example.org", "500")
        run_sync(self.db, self.client, batch_size=1)
        self.client.list_page.assert_called_with("next", 1)
        self.assertEqual(self.cursor(), "250")
        self.assertEqual(self.db.execute("SELECT count(*) FROM email_messages").fetchone()[0], 2)

    def test_wrong_profile_cannot_read_or_change_history(self):
        self.client.profile.return_value = ("other@example.org", "999")
        before = list(self.db.iterdump())
        with self.assertRaises(ValueError):
            run_sync(self.db, self.client)
        self.client.history_page.assert_not_called()
        self.assertEqual(list(self.db.iterdump()), before)

    def test_inflight_scan_cannot_write_or_pause_a_replacement_mailbox(self):
        # Recreate a first scan so SQLite can reuse both primary keys and the
        # initial page checkpoint while the old client is fetching metadata.
        with self.db:
            self.db.execute("DELETE FROM scan_runs")
        path = self.db.execute("PRAGMA database_list").fetchone()[2]

        def replace_mailbox(message_id):
            with closing(connect(path)) as other, other:
                other.execute("DELETE FROM mailboxes")
                ensure_mailbox(other, "replacement@example.org")
                other.execute(
                    "INSERT INTO scan_runs(mailbox_id, scan_type, status, start_history_id) "
                    "VALUES (1, 'initial', 'running', '250')"
                )
            return {"id": message_id, "internalDate": "42"}

        self.client.get_message.side_effect = replace_mailbox
        with self.assertRaises(ValueError):
            run_scan(self.db, self.client)
        self.assertEqual(self.db.execute("SELECT count(*) FROM email_messages").fetchone()[0], 0)
        self.assertEqual(self.db.execute(
            "SELECT status, fetched_count FROM scan_runs"
        ).fetchall(), [("running", 0)])
