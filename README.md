# Accounts Trackable

Accounts Trackable keeps a list of the websites where you’ve registered each email address. You add registrations yourself in the browser. A separate Windows command-line importer can read Gmail metadata with your permission. It doesn’t identify registrations or update the browser directory.

## Get started

Open [index.html](index.html) in a modern browser. Keep the project files together. No installation or server is required.

1. Select **Add website**, enter the website and the email address you used, then save.
2. Choose an email address in the filter to see its websites, or search by website or email.
3. Use the controls on a row to edit or delete that entry. Deleting an entry leaves your account on the website unchanged.

Accounts Trackable stores domains and email addresses in lower case. For example, `https://www.Example.com/profile` becomes `example.com`. You can record several email addresses for the same website, once per address.

## Privacy and storage

Entries stay in your browser’s local storage and don’t sync across devices. Anyone using the same browser profile can view them. Never enter passwords.

For local files, storage behaviour varies by browser. Reopen the same file in the same browser profile. Moving the file, clearing browser data or closing a private session can make entries unavailable.

## Try the offline SQLite importer

With Python 3.12, open PowerShell in the project folder. The offline commands use only the standard library.

```powershell
python -m trackable init
python -m trackable import-demo
```

Both databases live under `%LOCALAPPDATA%\Accounts Trackable\` by default. The `init` command prepares `accounts.db`. The demo creates its own `demo.db` and reads [four synthetic messages](trackable/pipelines/demo.json). Neither command changes your browser entries.

| Demo run | Fetched | Inserted | Skipped | Failed |
| --- | ---: | ---: | ---: | ---: |
| First run on an empty database | 4 | 2 | 1 | 1 |
| Repeat run | 4 | 0 | 3 | 1 |

One message deliberately has an invalid timestamp, so one failure is expected on each run. The importer skips duplicate IDs and records a new scan summary each time.

To choose a database, add `--db` after either command, for example `python -m trackable import-demo --db .\sample.db`. Only point `import-demo --db` at a disposable file because the demo occupies the database’s single mailbox slot.

## Connect Gmail on Windows

Run the offline demo first. Only connect a mailbox you control.

Live checks for [v0.1](CHANGELOG.md) covered an initial Gmail scan and two successful syncs with no new messages. Both syncs used an in-memory copy of the database. Tests for newly added messages and recovery used simulated Gmail responses.

1. From the project folder, run `python -m pip install -r requirements.txt` in your Python environment.
2. Follow [Google’s Gmail setup guide](https://developers.google.com/workspace/gmail/api/quickstart/python) to enable the Gmail API in a Google Cloud project. Configure the consent screen. For a personal Gmail account, choose **External**, keep the app in **Testing** and add your Gmail address under **Audience → Test users**.
3. Under **Data Access**, configure the [Gmail metadata scope](https://developers.google.com/workspace/gmail/api/auth/scopes) `https://www.googleapis.com/auth/gmail.metadata`. The importer requests only this scope.
4. Create a **Desktop app** OAuth client. Download its JSON file and save it outside the repository at `%LOCALAPPDATA%\Accounts Trackable\client_secret.json`. Running `python -m trackable init` creates the folder. Alternatively, supply `--client` with the file path on `connect`, `scan` and `sync`.
5. Run `python -m trackable connect`. Complete sign-in in the browser within 60 seconds, then check PowerShell for confirmation. The app uses a temporary callback on `127.0.0.1`. Each database accepts one mailbox.

Closing the browser tab leaves the command waiting because the browser doesn’t notify the app. Press Ctrl+C in PowerShell to cancel immediately.

### Run a small scan

```powershell
python -m trackable scan --limit 10 --batch-size 5
```

The default limit is 500 messages. Each page holds up to 100 messages by default, configurable from 1 to 500. The limit counts all listed IDs, including duplicates, messages that disappeared before retrieval and invalid records. Repeating a completed scan starts a fresh listing and skips previously imported IDs. A completed scan covers only the requested batch.

Press Ctrl+C to interrupt a scan. Rerun the same command to resume from the last committed page. The limit includes messages already processed in that run. If access expires, reconnect the same mailbox first. If Gmail rejects a saved page token, the importer tries listing from the beginning once. To cancel an unfinished scan and list again yourself, add `--restart`. Previously saved rows remain in place.

### Import new messages and check progress

After completing a scan, run these commands whenever you want to check for new messages and inspect local totals.

```powershell
python -m trackable sync --batch-size 100
python -m trackable status
```

The first sync starts from the Gmail history ID captured at the start of the earliest completed scan. Later runs use the last successful sync checkpoint. Sync imports newly added messages and skips duplicates. Older messages outside your original scan remain outside this coverage. The batch size controls paging, not the total number of changes. Rerun an interrupted sync to resume, or use `sync --restart` to start again from the saved baseline. The `status` command reads local aggregates without contacting Gmail.

If Gmail has expired the saved history ID, decide whether you want to import metadata across the **whole mailbox**. Recovery can take much longer and store substantially more data than the initial bounded scan. To proceed, run `python -m trackable sync --full-recovery`, then run `python -m trackable sync` again to catch up on messages added during recovery.

### Storage and disconnection

The local SQLite file is unencrypted. It stores your mailbox address, Gmail message IDs, timestamps, sender domains when available and scan progress. The importer discards full sender headers and never requests subjects, message bodies or attachments. Keep the database and OAuth JSON private.

The refresh token is stored in Windows Credential Manager and tied to the database path. If you use a custom database, pass the same `--db` path to every command targeting that database. Run `python -m trackable disconnect` before moving the file. This removes the local credential and leaves imported rows and Google consent intact. You can separately remove access in your Google Account.

### Clear local records

To remove the credential and then clear the mailbox, imported messages and scan history, run the following commands in order. Check the selected database first. Deletion cannot be undone from the app.

```powershell
python -m trackable disconnect
python -m trackable delete-data --yes
```

The second command clears SQLite rows only. It leaves the database file, OAuth client JSON, browser directory and Gmail messages in place. It does not securely erase disk contents or backups.

## Run the tests

Use Python 3.12 and Node.js 24. From the project folder, install the Python dependencies and run both suites. Automated tests use simulated Gmail responses and require no live mailbox.

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
node --test
```
