# Operations plans: mobile access, startup, failure notifications, off-machine backups

These are **plans only**. Nothing here has been installed, changed or enabled, and nothing will be until you approve
the specific step. Each plan says what exists today (measured on the production machine on 2026-12-29), what would
change, what needs your approval or participation, how to prove it worked, and how to undo it.

| # | Plan | Changes the machine? | Needs from you | Effort | Depends on |
|---|---|---|---|---|---|
| A | [Encrypted off-machine backups](#a-encrypted-off-machine-backups) | A new timer, one small tool, one stored public key | A destination in a **personal** account, a key custody decision, approval if it is paid | 1 day | none |
| B | [Start without Windows sign-in](#b-start-without-windows-sign-in) | Linger setting, a Windows scheduled task, a controlled reboot | Approval, a reboot window, one decision on the sign-in trade-off | 0.5 day plus the rehearsal | none |
| C | [Failure notifications](#c-failure-notifications) | A read-only watchdog timer, a notification channel | A channel decision, approval for anything outside the machine | 1-2 days | B (for the reboot case), Tailscale (for the private channel) |
| D | [Private mobile access with Tailscale](#d-private-mobile-access-with-tailscale) | Installs a Windows service and a network node | A personal tailnet, networking approval, the phone | 0.5 day plus phone testing | none (unlocks C's private channel) |

Suggested order: **A, B, C, D.** A protects against the one irreversible failure (losing the disk) and touches no
networking. B removes the largest source of silent downtime. C is only worth building once B makes outages rare enough
that an alert means something. D is last because it is the only change to networking.

Nothing below enables autonomous application submission, adds a paid managed AI dependency or sends private career
data to a third party. Anything that would is called out as a decision.

---

## A. Encrypted off-machine backups

**Today.** The 03:30 timer writes `~/northstar-backups/northstar-backup-<UTC>.tar.gz` (owner-only), verified and
pruned to 14. All copies are on the same disk as the data. Measured: 8 daily archives from 7.9 MB (24 Dec) to 85 MB
(29 Dec), growing because `search-history.sqlite3` keeps every run's full report; ten `predeploy-*` snapshot
directories; 2.0 GB in total with 931 GB free. Loss of the disk, theft or ransomware loses every copy. Archives made
without `--include-secrets` contain résumés, job and application history, but no credentials.

**Threat model.** Protect against loss of the machine. The off-machine copy contains private career records, so it
must be unreadable to the storage provider and to anyone who gets into the account.

**Design.**

1. **Encrypt before it leaves the machine with a public key.** [`age`](https://github.com/FiloSottile/age) encrypts to a
   *recipient* (public) key, so the mini PC holds only the key that can encrypt, never the one that can decrypt. A stolen
   machine then does not expose the remote copies. The private key is created on a different device you control and kept
   in a place that survives the loss of the mini PC (a password manager entry and a printed copy).
2. **Ship only what `backup_northstar.py` already verified.** A new timer (for example 04:15, after the 03:30 backup and
   away from the 08:00/12:00/17:00 runs) takes the newest archive, refuses to ship one that fails `verify`, refuses one
   made with `--include-secrets`, runs `age -r <recipient> -o <archive>.age <archive>`, and uploads the `.age` file with
   the destination's own client or `rclone`. Gmail tokens are never shipped.
3. **Destination, simplest first** (your decision; a **personal** account, never a work or school account):

   | Option | Network/account | Notes |
   |---|---|---|
   | USB drive left in the mini PC | none | Copy after 03:30. Still the same room, so it does not cover fire or theft. |
   | Personal cloud storage (a free tier is enough for 14 daily copies, about 1.2 GB at today's size) | a personal account and one API credential on the mini PC | Credential scope should be limited to one folder or bucket. Some providers charge: a **paid** service needs your approval. |
   | A second computer you own, pulling over Tailscale | needs plan D first | The mini PC exposes nothing; the other machine pulls the already-encrypted files. |

4. **Keep a different retention remotely.** For example the newest 14 dailies, 4 weeklies and 3 monthlies. The local
   `--keep` is unchanged.
5. **The shipper reports, it does not assume.** It writes `last-offsite.json` (time, archive name, size, SHA-256 of the
   `.age` file, and the result of re-reading the remote copy's size or hash). Plan C alerts when this is older than
   48 hours.

**Approvals and participation.** Choice of destination and account; creating and storing the private key; the one
credential placed on the mini PC; approval if the storage is paid.

**Validation (all must pass before it is called done).**

* A restore drill from the *remote* copy on a different machine: download, `age -d` with the private key,
  `python backup_northstar.py verify`, `restore --target <temp>`, then `python -m unittest discover` in the restored
  tree. This proves the key custody, not just the upload.
* The remote file cannot be opened without the private key (try it without).
* With the network disabled, the shipper fails loudly and leaves the local archive untouched.
* The shipper skips an archive that fails `verify` and one containing secrets (tested with synthetic archives).

**Rollback.** Disable the timer; delete the remote folder; revoke the storage credential. Local backups are unaffected.

**Risks.** Losing the private key makes the remote copies unreadable: that is why the drill is part of the plan. Archive
size will keep growing until the [retention proposal](retention-and-archival.md) is decided; its compact-history option
would slow that growth.

---

## B. Start without Windows sign-in

**Today (measured).**

* The Windows task **Northstar Job Search Keepalive** has a **logon** trigger and an interactive-token principal, so it
  only runs once someone signs in. `StartWhenAvailable` is true.
* WSL has `systemd=true`; user lingering is **off** (`Linger=no`). The dashboard, model server and timers are user
  units, so they exist only while a session for that user exists.
* The Windows host was last restarted on 2026-11-23 and has had an interactive (remote desktop) session since, which is
  the only reason the user units have kept running. An update restart or power loss would leave WSL stopped at the
  sign-in screen until someone signs in. No Windows Update restart policy is configured.
* The 8:00, 12:00 and 17:00 searches use `Persistent=true`, so one missed slot runs once after recovery.

**Options.**

| Option | What it takes | Trade-off |
|---|---|---|
| **1. Linger plus a startup task for the user, no stored password (recommended)** | `loginctl enable-linger`, and a scheduled task triggered **At startup** running the keepalive as the same Windows user with "Run whether user is logged on or not" (S4U) | No password stored. WSL does not always start from a non-interactive session, so it must be proven by the rehearsal below. |
| 2. Windows auto-logon | Sysinternals Autologon (stores the password as an LSA secret) | Works reliably, but anyone with physical access to the machine reaches a signed-in desktop. Needs your explicit approval. |
| 3. Keep sign-in and reduce the chance of a reboot | Configure active hours or "notify to schedule restart"; rely on plan C to say when it happens | No system-level change to sign-in, but an outage still needs you. |

**Plan for option 1.**

1. Record the current state: `loginctl show-user $USER -p Linger`, the task's XML export (kept so it can be restored),
   `systemctl --user list-timers`.
2. `loginctl enable-linger $USER` inside Ubuntu.
3. Add a second task, **Northstar Job Search Startup**: trigger At startup, same action as the keepalive, run whether
   or not the user is signed in, no password stored. Leave the existing logon task in place until the rehearsal passes.
4. Rehearse a reboot (see below). If WSL does not start without a session, stop and fall back to option 2 or 3 with
   your decision; do not leave the system half-changed.

**Rehearsal.** Choose a window with no search or backup (for example 18:00-02:30 Central: after the 17:00 run finishes
and before the 03:30 backup). Reboot without signing in. Do **not** start the check with `wsl.exe`: running any `wsl.exe`
command from a remote session starts the distribution on demand, which would produce a false pass. Instead:

1. Wait ten minutes, then make the first remote connection and note its time.
2. Read `systemctl --user show ed-private-job-dashboard.service ed-northstar-llm.service -p ActiveEnterTimestamp`.
   **Pass** only if both timestamps are earlier than your first connection, and `systemctl --user list-timers` shows the
   next slot.
3. Leave the machine unsigned until the next scheduled slot and confirm that run started on its own
   (`journalctl --user -u ed-private-job-search`).

**Pass criteria.** After an unattended reboot: services active within 5 minutes of boot, next scheduled run executes,
dashboard answers on loopback, backups still run at 03:30. Measure and record the time from boot to ready.

**Rollback.** Disable the new task, `loginctl disable-linger $USER`, re-import the saved task XML. No data is touched.

**Not verifiable remotely.** The firmware setting "restore power after AC loss" must be set by someone at the machine.

---

## C. Failure notifications

**Today.** The dashboard shows a banner when the latest scheduled run failed or a slot was missed, and the Agents view
shows source health. Nothing reaches you while the dashboard is closed. The existing Gmail send needs a fresh approval
of every message, so it cannot send an unattended alert. Measured on the current production data: every scheduled run
since the regex fix ended as "partial" (16-20 minutes), because a few slow Workday boards hit their time cap. **Alerting
on "partial" would fire on every run and be ignored**, so the rules below key on outcomes that need action.

**Design.**

1. **A separate watchdog that only reads.** `northstar_watchdog.py` is a pure function from status inputs to a list of
   incidents, run by its own user timer every 15 minutes. It uses the standard library, writes nothing but its own
   de-duplication state, and is tested with synthetic inputs. It lives outside the search process so a hung search
   cannot silence it.
2. **What counts as an incident.**

   | Incident | Rule |
   |---|---|
   | Scheduled run failed | latest run status failed or error |
   | Missed run | more than 90 minutes after a slot with no run started since it |
   | Run too long | the discovery stage running longer than 45 minutes (observed runs take 16-20 minutes; the stage's own limit is 2,400 seconds, the service's 9,000) |
   | Nothing fresh | no run with retrieved postings in 14 hours |
   | Zero retrieved | a completed run that retrieved no postings |
   | Backup stale | newest local archive older than 48 hours, or the off-machine record older than 48 hours |
   | Services down | dashboard or model service inactive |
   | Disk | less than 10 GB free |
   | Source starved | a source family with boards unread for 72 hours: goes in a weekly digest, not an alert |
3. **Content-free messages.** An alert says what kind of incident and where to look ("Northstar: scheduled run failed at
   12:00. Open the Agents view."). It never contains job titles, companies, résumé text, candidate data or a URL with a
   token.
4. **One alert per incident**, a reminder after 24 hours, and a recovery message. State is kept in a small local file.
5. **Dead-man's switch.** The watchdog lives in WSL, so it cannot report that WSL is down. A Windows task that runs every
   30 minutes and checks the distribution is running (and alerts when it is not, once plan B has made that unexpected) closes
   that gap without any external service.

**Channels (your decision).**

| Channel | Privacy | Needs |
|---|---|---|
| Windows notification from a scheduled task | stays on the machine | someone at the desktop; nothing if no one is signed in |
| **Self-hosted push over the tailnet** (for example an ntfy server on the mini PC, phone app subscribed over Tailscale) | nothing leaves your network; content-free anyway | plan D, one more service and one more phone app |
| A hosted push or email service | content-free messages still reveal when your search fails | an account with a third party and possibly payment, so approval is required |
| Gmail send with a new, narrower, send-to-self consent | Google already holds your mail | a new consent flow that allows an unattended fixed template; today's flow does not |

Recommended: a Windows notification right away (no approval beyond the scheduled task), and the self-hosted push after
plan D. Do not use a hosted service without approval.

**Validation.** Unit tests with synthetic incidents for every rule above, including "partial is not an incident" and
de-duplication. A fire drill: feed a synthetic failed status and confirm exactly one alert, one reminder and one
recovery message. Record the false-alert rate over two weeks of natural runs; more than one non-actionable alert per
week means a rule is wrong.

**Rollback.** Disable the timers. No data is changed.

---

## D. Private mobile access with Tailscale

The design, threat model, application changes and phone installation steps are already written and tested at the
application level in [`mobile-access.md`](mobile-access.md). This plan adds the order, the approvals and the acceptance
test. **Measured:** Tailscale is not installed on the Windows host; nothing about a tailnet has been verified.

**Order.**

1. **You** create a tailnet under a **personal** identity (not a work account), enable MagicDNS and HTTPS certificates in
   the admin console, and install the phone app.
2. **Approval:** installing Tailscale on the Windows host (a Windows service and a network adapter), enabled for
   unattended operation so it also works before sign-in (this is what makes it compatible with plan B).
3. Configure the dashboard's trusted host list and optional `tailscale_users` allowlist as described in
   `mobile-access.md`, then `tailscale serve --bg --https=443 http://127.0.0.1:8765`. Never run `tailscale funnel`.
4. Install the PWA on the phone.

**Acceptance test on a physical phone** (record pass or fail for each):

* On mobile data with Wi-Fi off and Tailscale on: the address loads the sign-in page over HTTPS with a valid
  certificate.
* Tailscale off on the phone: the address does not load. A device outside the tailnet cannot reach it.
* One-use sign-in link works once and not twice; the session lasts as configured; `--revoke-sessions` ends it.
* A posting opens, the history-review queue is usable with touch, and one reversible action (dismiss, then undo) is saved.
* The PWA installs, launches full-screen, and shows the offline page rather than a browser error when disconnected.
* `tailscale serve status` shows only the intended proxy and `tailscale funnel status` shows nothing public.

**Rollback.** `tailscale serve reset`, `job_dashboard.py --revoke-sessions`, remove the device from the admin console,
stop and uninstall the service. The dashboard returns to loopback-only, which is its default.

**Until this is done**, the phone interface is validated only by automated browser tests at phone sizes, not on a real
phone and not over Tailscale. That is the honest status.

---

## What needs your decision

1. Backup destination and account (A), who holds the private key, and whether any paid storage is acceptable.
2. Sign-in trade-off for startup (B: option 1, 2 or 3) and a reboot window.
3. Notification channel (C) and whether a Windows notification is enough for now.
4. A personal tailnet and approval to install Tailscale on the Windows host (D).
5. The retention option in [`retention-and-archival.md`](retention-and-archival.md), because it sets the size of what A ships.
