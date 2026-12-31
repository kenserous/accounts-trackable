import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from trackable.database.connection import connect, initialize
from trackable.database.repository import ensure_mailbox
from trackable.errors import InvalidPageToken, ServiceError
from trackable.pipelines.scan import run_scan


class ScanTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "scan.db"
        self.db = self.enterContext(closing(connect(self.path)))
        initialize(self.db)
        with self.db:
            ensure_mailbox(self.db, "owner@example.org")
        self.client = Mock(spec=["profile", "list_page", "get_message"])
        self.client.profile.return_value = ("owner@example.org", "101")
        self.client.list_page.side_effect = self.list_page
        self.client.get_message.side_effect = self.message

    def test_scan_cannot_claim_an_unconnected_database(self):
        with self.db:
            self.db.execute("DELETE FROM mailboxes")
        with self.assertRaises(ValueError):
            run_scan(self.db, self.client)
        self.client.list_page.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM mailboxes").fetchone()[0], 0)

    @staticmethod
    def list_page(page_token, size):
        # Opaque tokens let the test catch a scan that tries to compute its own offset.
        ids = ["a", "b", "c", "d", "e"]
        start = ids.index(page_token.removeprefix("next-")) if page_token else 0
        end = start + size
        return ids[start:end], "next-" + ids[end] if end < len(ids) else None

    @staticmethod
    def message(message_id):
        return {"id": message_id, "internalDate": "1234"}

    def interrupt_second_page(self, error):
        # Message c has been fetched when d fails. Neither belongs in the checkpoint.
        self.client.get_message.side_effect = [self.message(i) for i in "abc"] + [error]
        with self.assertRaises(type(error)):
            run_scan(self.db, self.client, limit=4, batch_size=2)
        self.client.reset_mock()
        self.client.get_message.side_effect = self.message

    def test_resume_after_interrupt_uses_saved_page_and_remaining_budget(self):
        self.interrupt_second_page(KeyboardInterrupt())
        self.db.close()
        # Reopen the file to prove the checkpoint survives a process restart.
        with closing(connect(self.path)) as db:
            initialize(db)
            self.assertEqual(db.execute(
                "SELECT status, start_history_id, next_page_token, fetched_count, "
                "inserted_count FROM scan_runs"
            ).fetchall(), [("paused", "101", "next-c", 2, 2)])
            self.assertEqual(db.execute("SELECT count(*) FROM email_messages").fetchone()[0], 2)
            self.client.profile.return_value = ("owner@example.org", "102")
            counts = run_scan(db, self.client, limit=4, batch_size=2)
            self.client.list_page.assert_called_once_with("next-c", 2)
            self.assertEqual(counts, dict(fetched=4, inserted=4, skipped=0, failed=0))
            self.assertEqual(db.execute(
                "SELECT status, start_history_id, next_page_token FROM scan_runs"
            ).fetchall(), [("completed", "101", None)])

    def test_limit_trims_last_page_and_replay_only_skips(self):
        first = run_scan(self.db, self.client, limit=3, batch_size=2)
        self.assertEqual(first, dict(fetched=3, inserted=3, skipped=0, failed=0))
        self.assertEqual(self.client.get_message.call_count, 3)
        again = run_scan(self.db, self.client, limit=3, batch_size=2)
        self.assertEqual(again, dict(fetched=3, inserted=0, skipped=3, failed=0))
        self.assertEqual(self.db.execute("SELECT count(*) FROM email_messages").fetchone()[0], 3)

    def test_expired_page_token_restarts_without_duplicating_saved_rows(self):
        self.interrupt_second_page(ServiceError("offline"))

        def expired(page_token, size):
            if page_token == "next-c":
                raise InvalidPageToken("expired")
            return self.list_page(page_token, size)

        # A different page size on the new listing gives us a fresh continuation token.
        self.client.list_page.side_effect = expired
        counts = run_scan(self.db, self.client, limit=5, batch_size=3)
        self.assertEqual(counts, dict(fetched=5, inserted=3, skipped=2, failed=0))
        self.assertEqual(self.db.execute(
            "SELECT status FROM scan_runs ORDER BY scan_id"
        ).fetchall(), [("cancelled",), ("completed",)])

    def test_explicit_restart_cancels_checkpoint_but_preserves_messages(self):
        self.interrupt_second_page(KeyboardInterrupt())
        counts = run_scan(self.db, self.client, limit=5, batch_size=2, restart=True)
        self.assertEqual(counts, dict(fetched=5, inserted=3, skipped=2, failed=0))
        self.assertEqual(self.db.execute(
            "SELECT status FROM scan_runs ORDER BY scan_id"
        ).fetchall(), [("cancelled",), ("completed",)])

    def test_process_exit_can_leave_a_running_checkpoint(self):
        self.interrupt_second_page(KeyboardInterrupt())
        # An abrupt termination skips the exception handler that marks the scan paused.
        with self.db:
            self.db.execute("UPDATE scan_runs SET status = 'running', error_code = NULL")
        counts = run_scan(self.db, self.client, limit=4, batch_size=2)
        self.client.list_page.assert_called_once_with("next-c", 2)
        self.assertEqual(counts, dict(fetched=4, inserted=4, skipped=0, failed=0))

    def test_wrong_mailbox_cannot_resume_or_cancel_saved_scan(self):
        self.interrupt_second_page(ServiceError("offline"))
        before = list(self.db.iterdump())
        self.client.profile.return_value = ("other@example.org", "999")
        for restart in (False, True):
            with self.subTest(restart=restart), self.assertRaises(ValueError):
                run_scan(self.db, self.client, restart=restart)
            self.assertEqual(list(self.db.iterdump()), before)
        self.client.list_page.assert_not_called()

    def test_missing_message_is_skipped_and_malformed_timestamp_is_failed(self):
        self.client.get_message.side_effect = [None, {"id": "b"}, self.message("c")]
        counts = run_scan(self.db, self.client, limit=3)
        self.assertEqual(counts, dict(fetched=3, inserted=1, skipped=1, failed=1))

    def test_invalid_limits_do_not_start_a_scan(self):
        for option, values in (("limit", (0, -1, 1.5)), ("batch_size", (0, -1, 1.5, 501))):
            for value in values:
                with self.subTest(option=option, value=value), self.assertRaises(ValueError):
                    run_scan(self.db, self.client, **{option: value})
        self.client.list_page.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM scan_runs").fetchone()[0], 0)
