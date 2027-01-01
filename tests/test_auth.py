import json
import sys
import unittest
from argparse import Namespace
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from trackable import auth
from trackable.__main__ import main
from trackable.database.connection import connect, initialize
from trackable.errors import ServiceError, SignInCancelled


class AuthTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.args = Namespace(command="connect", client=root / "client.json", db=root / "local.db",
                              limit=5, batch_size=2, restart=False)
        self.args.client.write_text(json.dumps({"installed": {
            "client_id": "fake", "client_secret": "synthetic", "token_uri": "https://example.org"
        }}))
        self.db = self.enterContext(closing(connect(self.args.db)))
        initialize(self.db)
        # No test touches a Windows credential or makes a live Gmail request.
        self.vault = self.enterContext(patch.object(auth, "vault"))
        self.session = self.enterContext(patch.object(auth, "AuthorizedSession"))
        self.http = self.session.return_value.__enter__.return_value
        self.http.get.return_value.status_code = 200
        self.http.get.return_value.json.return_value = dict(emailAddress="me@example.org", historyId="1")

    def test_desktop_flow_uses_state_pkce_and_only_metadata(self):
        def simulate(flow, **options):
            self.assertEqual(options["host"], "127.0.0.1")
            self.assertEqual(options["port"], 0)
            flow.redirect_uri = "http://127.0.0.1:12345/"
            url, state = flow.authorization_url()
            query = parse_qs(urlsplit(url).query)
            self.assertTrue(state)
            self.assertEqual(query["code_challenge_method"], ["S256"])
            self.assertEqual(query["scope"], [auth.SCOPE])
            self.assertEqual(query["access_type"], ["offline"])
            return Mock(refresh_token="synthetic-refresh")

        config = auth.desktop_config(self.args.client)
        self.assertEqual(config["token_uri"], auth.TOKEN_URI)
        with patch.object(auth, "run_local_server", simulate):
            auth.execute(self.db, self.args)
        self.vault.assert_called_with("save", auth.credential_key(self.args.db), "synthetic-refresh")
        self.assertNotIn("synthetic-refresh", " ".join(self.db.iterdump()))

    def test_cancelled_connect_leaves_credentials_and_mailbox_untouched(self):
        args = ["trackable", "connect", "--db", str(self.args.db), "--client", str(self.args.client)]
        for reason in ("access_denied", "interrupt", "browser_unavailable"):
            with self.subTest(reason=reason):
                self.vault.reset_mock()
                output = StringIO()
                with (
                    patch.object(auth, "_CallbackServer") as listener,
                    patch.object(auth.webbrowser, "open", return_value=reason != "browser_unavailable"),
                    patch.object(auth.InstalledAppFlow, "fetch_token") as exchange,
                    patch.object(sys, "argv", args),
                    patch.object(sys, "stdout", output),
                    patch.object(sys, "stderr", output),
                    self.assertRaises(SystemExit) as result,
                ):
                    server = listener.return_value.__enter__.return_value
                    server.server_port = 12345
                    server.query = "error=access_denied" if reason == "access_denied" else None
                    server.handle_request.side_effect = KeyboardInterrupt()
                    main()
                self.assertEqual(result.exception.code, 130)
                exchange.assert_not_called()
                listener.return_value.__exit__.assert_called_once()
                self.assertNotRegex(output.getvalue().lower(), "traceback|resume|scan|checkpoint")
                self.vault.assert_called_once_with("read", auth.credential_key(self.args.db))
                self.session.assert_not_called()
                self.assertFalse(self.db.execute("SELECT 1 FROM mailboxes").fetchone())

    def test_vault_failure_rolls_back_binding(self):
        self.vault.side_effect = [None, ServiceError("unavailable")]
        with patch.object(auth, "authorise"), self.assertRaises(ServiceError):
            auth.execute(self.db, self.args)
        self.assertFalse(self.db.execute("SELECT 1 FROM mailboxes").fetchone())

    def test_browser_timeout_cancels_before_credentials_are_saved(self):
        # Move past the deadline without opening a browser or listening on a port.
        with (
            patch.object(auth, "_CallbackServer") as listener,
            patch.object(auth.webbrowser, "open", return_value=True),
            patch.object(auth.time, "monotonic", side_effect=[0, 61]),
        ):
            server = listener.return_value.__enter__.return_value
            server.server_port = 12345
            server.query = None
            with self.assertRaises(SignInCancelled):
                auth.execute(self.db, self.args)
            server.handle_request.assert_not_called()
        self.vault.assert_called_once_with("read", auth.credential_key(self.args.db))
        self.session.assert_not_called()
        self.assertFalse(self.db.execute("SELECT 1 FROM mailboxes").fetchone())

    def test_reconnect_cannot_replace_another_mailbox(self):
        self.db.execute("INSERT INTO mailboxes(email_address) VALUES ('other@example.org')")
        self.db.commit()
        with patch.object(auth, "authorise"), self.assertRaises(ValueError):
            auth.execute(self.db, self.args)
        self.vault.assert_called_once_with("read", auth.credential_key(self.args.db))

    def test_stale_credential_does_not_authorise_a_recreated_database(self):
        self.args.command = "scan"
        self.vault.return_value = "stale"
        with self.assertRaisesRegex(ServiceError, "connect"):
            auth.execute(self.db, self.args)
        self.session.assert_not_called()

    def test_disconnect_needs_no_client_or_mailbox(self):
        self.args.command = "disconnect"
        self.args.client.unlink()
        auth.execute(None, self.args)
        self.vault.assert_called_once_with("delete", auth.credential_key(self.args.db))
        self.session.assert_not_called()
