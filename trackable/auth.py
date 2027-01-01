"""Desktop OAuth for one mailbox per local database."""

import hashlib
import json
import socket
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from trackable.database.repository import ensure_mailbox
from trackable.errors import ServiceError, SignInCancelled
from trackable.gmail import Gmail
from trackable.pipelines.scan import run_scan, run_sync

SCOPE = "https://www.googleapis.com/auth/gmail.metadata"
TOKEN_URI = "https://oauth2.googleapis.com/token"


def desktop_config(path):
    try:
        config = json.loads(path.read_text(encoding="utf-8"))["installed"]
        if not all(isinstance(config[k], str) and config[k] for k in ("client_id", "client_secret")):
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        raise ServiceError(f"Provide a Google Desktop OAuth client JSON file at {path}.") from None
    # Only take the client identity from disk. Never send tokens to a configurable host.
    return dict(client_id=config["client_id"], client_secret=config["client_secret"],
                auth_uri="https://accounts.google.com/o/oauth2/auth", token_uri=TOKEN_URI)


def credential_key(path):
    # Separate custom databases without exposing their paths in Credential Manager.
    identity = str(path.resolve()).casefold().encode()
    return "Accounts Trackable/" + hashlib.sha256(identity).hexdigest()


def vault(action, key, token=None):
    try:
        # Select the Windows backend explicitly so a plaintext fallback cannot be used.
        from keyring.backends.Windows import WinVaultKeyring
        store = WinVaultKeyring()
        # The backend's enterprise default can roam with a Windows profile.
        store.persist = "local machine"
        if action == "save":
            store.set_password(key, "gmail", token)
        elif action == "delete":
            if store.get_password(key, "gmail"):
                store.delete_password(key, "gmail")
        else:
            return store.get_password(key, "gmail")
    except Exception:
        raise ServiceError("Windows Credential Manager unavailable. Check Windows access.") from None


class _CallbackServer(HTTPServer):
    allow_reuse_address = False
    query = None

    def server_bind(self):
        # Preserve Google's exclusive loopback binding on Windows.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _CallbackHandler(BaseHTTPRequestHandler):
    timeout = 0.25

    def log_message(self, *args):
        # The request URL contains a one-time authorisation code.
        pass

    def do_GET(self):
        callback = urlsplit(self.path)
        params = parse_qs(callback.query)
        if callback.path != "/" or params.get("state") != [self.server.state]:
            self.send_error(400)
            return
        self.server.query = callback.query
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b"Return to Accounts Trackable to check the sign-in result.")


def run_local_server(flow, *, host, port, timeout_seconds):
    # Google's helper blocks on one long socket wait. Short waits give the
    # Windows main thread a chance to handle Ctrl+C without a worker thread.
    with _CallbackServer((host, port), _CallbackHandler) as server:
        flow.redirect_uri = f"http://{host}:{server.server_port}/"
        url, server.state = flow.authorization_url(prompt="consent")
        print(f"Complete Gmail sign-in in your browser within {timeout_seconds} seconds. "
              "If you close the tab or get stuck, press Ctrl+C here to cancel.", flush=True)
        if not webbrowser.open(url, new=1):
            raise SignInCancelled("Could not open the browser. Check your default browser and retry.")
        deadline = time.monotonic() + timeout_seconds
        while server.query is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SignInCancelled("Sign-in timed out. Run python -m trackable connect again.")
            server.timeout = min(remaining, 0.2)
            server.handle_request()
    if parse_qs(server.query).get("error") == ["access_denied"]:
        raise SignInCancelled("Google sign-in cancelled.")
    # As in Google's helper, OAuthlib parses an HTTPS-form callback locally.
    # The actual redirect remains HTTP loopback. The flow checks state and PKCE.
    response = flow.redirect_uri.replace("http://", "https://", 1) + "?" + server.query
    flow.fetch_token(authorization_response=response, timeout=15)
    return flow.credentials


def authorise(config):
    try:
        # The installed-app flow checks state and binds an ephemeral loopback port.
        flow = InstalledAppFlow.from_client_config(
            {"installed": config}, [SCOPE], autogenerate_code_verifier=True)
        credentials = run_local_server(flow, host="127.0.0.1", port=0, timeout_seconds=20)
    except SignInCancelled:
        raise
    except KeyboardInterrupt:
        raise SignInCancelled("Google sign-in cancelled.") from None
    except Exception:
        # OAuth errors may contain the callback URL and one-time authorisation code.
        raise ServiceError("Google sign-in failed or timed out. Run python -m trackable connect again.") from None
    if not credentials.refresh_token:
        raise ServiceError("No refresh token received. Reconnect Gmail.")
    return credentials


def execute(conn, args):
    key = credential_key(args.db)
    if args.command == "disconnect":
        vault("delete", key)
        print("Local Gmail credentials removed. Imported data and Google consent are unchanged.")
        return
    config = desktop_config(args.client)
    saved = vault("read", key)
    if args.command == "connect":
        credentials = authorise(config)
        with AuthorizedSession(credentials) as session:
            email, _ = Gmail(session).profile()
        # A different Google account must never replace a working connection.
        with conn:
            # Roll back the mailbox claim if Windows refuses the credential write.
            ensure_mailbox(conn, email)
            vault("save", key, credentials.refresh_token)
        print("Gmail connected.")
        return
    if not saved or not conn.execute("SELECT 1 FROM mailboxes").fetchone():
        raise ServiceError("Run python -m trackable connect first.")
    credentials = Credentials(None, refresh_token=saved, token_uri=TOKEN_URI,
                              client_id=config["client_id"], client_secret=config["client_secret"],
                              scopes=[SCOPE])
    with AuthorizedSession(credentials) as session:
        if args.command == "sync":
            client = Gmail(session, allow_listing=args.full_recovery)
            return run_sync(conn, client, args.batch_size, args.restart)
        return run_scan(conn, Gmail(session), args.limit, args.batch_size, args.restart)
