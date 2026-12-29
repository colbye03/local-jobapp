# Northstar backup and recovery

A copy of the application directory is **not** enough to rebuild Northstar. The state that matters is spread across
the application directory, the user-level systemd units, and the local model runtime. `backup_northstar.py` captures
all of it in one verifiable archive and can restore it.

## What a backup contains

| Included | Notes |
|---|---|
| Application code, tests, `requirements*.txt` | Everything top-level `*.py`, `*.service`, `*.timer` |
| `northstar.sqlite3`, `search-history.sqlite3` | Consistent snapshots taken with SQLite's backup API, so rows still in the write-ahead log are included; each snapshot is integrity-checked |
| JSON and Markdown state | Application ledger, candidates, Gmail job index, job reviews, watchlist, candidate profile, chat history, search checkpoints, latest report, inference profiles |
| `resumes/` | Master résumés, source résumés, `masters-manifest.json`, `format-standard.json`, every generated résumé and PDF |
| `data/`, `pwa_assets/` | The employer seed registry and benchmark cases the code loads at run time, and the home-screen icons the installable app serves. They are public project files, but a restored installation is degraded without them (no seed employers, no app icons). Dot-files, temp files and symlinks inside them are skipped |
| Installed user systemd units (`ed-*.service`, `ed-*.timer`) | Plus a record of which were symlinks and which targets had them enabled |
| Model identity | File names, sizes, the recorded model checksum and the llama.cpp build. **Not the model weights.** |
| `manifest.json` | SHA-256 and size of every file, creation time, what was left out and why |

| Deliberately left out | Why |
|---|---|
| Gmail OAuth client files and tokens, `dashboard-password`, `inference-server.key` | Credentials. Included only with `--include-secrets`. The inference key regenerates itself; the dashboard no longer reads `dashboard-password`; Gmail must be re-authorised after a restore unless you included secrets |
| `dashboard-sessions.sqlite3`, lock files, temp files, markers, inference status | Runtime state. Restoring old logins or locks would be harmful |
| `.gmail-venv/` | Rebuilt from `requirements-gmail.txt` |
| Model weights and the llama.cpp runtime | Several GB; rebuilt from the identity recorded in the manifest |

Anything in the application directory that the tool does not recognise is **not** silently dropped: it is listed under
`skipped` in the manifest and in the command output.

## Everyday use

```bash
python backup_northstar.py backup                  # ~/northstar-backups/northstar-backup-<UTC timestamp>.tar.gz
python backup_northstar.py backup --include-secrets # also store Gmail tokens (keep this archive private!)
python backup_northstar.py verify ARCHIVE          # re-hash every file, integrity-check both databases
python backup_northstar.py status                  # exit 1 if there is no backup or the newest is older than 48 h
```

* Backups are written to `~/northstar-backups` (directory `0700`, archives `0600`). The tool **refuses** a destination
  inside the application directory so backups can never enter source control or back themselves up.
* A partial file is never left behind: an archive appears only when complete.
* Databases are streamed, so they may be large (other files are limited to 512 MiB). `search-history.sqlite3` keeps
  every run's full report, so it and the archives grow with each run.
* `--keep N` (default 14) keeps the new archive plus the newest `N-1` others.
* Install the daily timer once: `systemctl --user link ~/job-search-agent/ed-northstar-backup.service &&
  systemctl --user enable --now ~/job-search-agent/ed-northstar-backup.timer`. It runs at 03:30 Central, away from the
  08:00, 12:00 and 17:00 search runs, with idle I/O priority.
* Check `systemctl --user list-timers` and `python backup_northstar.py status` as part of routine health checks.

## Recovering a complete installation

Recovery point objective is the age of the newest archive (at most about 24 hours with the daily timer).

1. **Prepare the machine.** Python 3.12 or newer, LibreOffice (résumé page counting), and the llama.cpp runtime. Copy
   the archive to the machine.
2. **Get the restore script out of the archive** (it is inside, so you do not need the old machine):
   `tar -xzOf ARCHIVE app/backup_northstar.py > backup_northstar.py`
3. **Verify before trusting it:** `python3 backup_northstar.py verify ARCHIVE`. Any changed, missing, extra or unsafe
   file, or a database that fails its integrity check, aborts with an explanation and writes nothing.
4. **Restore:** `python3 backup_northstar.py restore ARCHIVE --target ~/job-search-agent`. The tool verifies the whole
   archive again, stages every file, re-checks its hash, and only then moves files into place. It refuses to replace any
   existing file unless you pass `--overwrite`. It prints the unit files it restored under `<target>/systemd/` and the
   units that were enabled (`enable`).
5. **Rebuild the Python environment:**
   `python3 -m venv .gmail-venv && .gmail-venv/bin/pip install -r requirements-gmail.txt`
6. **Re-install the schedule.** Copy `systemd/*` to `~/.config/systemd/user/`. For units that were symlinks in the
   manifest (the search service and timer, the backup units), link them from the application directory instead:
   `systemctl --user link ~/job-search-agent/<unit>`. Then `systemctl --user daemon-reload` and
   `systemctl --user enable --now <each unit listed under "enable">`, and `loginctl enable-linger $USER` so user units
   run without a login session.
7. **Rebuild the model runtime.** `manifest.json` → `model` lists the model file name and size, the recorded
   `model_sha256` and the llama.cpp `build`. Download the same model and runtime, place them where `local_inference.py`
   expects them, and confirm the checksum matches before starting `ed-northstar-llm.service`.
8. **Restore credentials.** Gmail: re-run the Google authorisation (or restore from an `--include-secrets` archive).
   The inference key regenerates automatically.
9. **Smoke test.** `python -m unittest discover` (all tests pass without private data), open the dashboard on
   `127.0.0.1:8765`, confirm the application ledger and pipeline match what you expect, and
   `systemctl --user list-timers` shows the next search run.

### Restoring over a live installation

Stop the dashboard, the inference service and the search timer first, then restore with `--overwrite`. The tool removes
any stale `-wal`/`-shm` files next to a restored database; leaving them would let SQLite replay an old journal onto the
restored file. Start the services again afterwards.

## What this does not protect against

* **Loss of the machine or its disk.** The default location is on the same machine. Copy archives somewhere else you
  control. They contain résumés, job history and application records, so store them privately (or encrypt them).
  Archives made without `--include-secrets` hold no credentials.

  Options, simplest first (none is set up; each needs your decision):
  1. A USB drive left in the mini PC, copied after the 03:30 backup. No network or account involved.
  2. An archive encrypted before it leaves the machine (for example `age` or 7-Zip AES-256, with a passphrase only you
     hold), stored in a **personal** cloud account. Never a work or school account.
  3. A periodic pull to another computer you own over Tailscale, once private access is set up.

  A concrete design (encrypt to a public key so the mini PC never holds the decryption key, ship only verified
  archives made without secrets, a restore drill from the remote copy, and a staleness alert) is in
  [`operations-plans.md`](operations-plans.md#a-encrypted-off-machine-backups). It is a plan; nothing is set up.
* **Silent corruption before the backup ran.** The integrity check proves a snapshot is a healthy SQLite file, not that
  its contents are correct.
* **Model weights and the runtime**, which must be re-downloaded.

## Recovery drill

Prove restores work before you need one. Quarterly, or after any large change:

```bash
python backup_northstar.py backup
python backup_northstar.py verify ~/northstar-backups/<newest archive>
python backup_northstar.py restore ~/northstar-backups/<newest archive> --target /tmp/restore-check
cd /tmp/restore-check && python -m unittest discover    # run with the venv's python
rm -rf /tmp/restore-check                               # it contains private résumés
```
