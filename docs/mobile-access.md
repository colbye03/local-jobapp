# Northstar on your phone

Northstar is a Progressive Web App (PWA). The same dashboard that runs on the mini PC can be installed on an iPhone or
Android phone, reached privately over your own Tailscale network, at home or away. There is one backend, one SQLite
database and one local model; the phone is only a screen and keyboard.

> **Status: implemented and tested in a browser, not yet deployed.** Everything below under
> [Production setup](#production-setup-requires-approval) changes the mini PC's networking and must be approved before it
> is done. Nothing in this repository enables it: with no configuration the dashboard behaves exactly as before and
> accepts only `127.0.0.1` / `localhost`. Phone installation has **not** been validated on a physical iOS or Android
> device, and remote connectivity has **not** been tested through a real tailnet; see [Limitations](#limitations).

## Design

```mermaid
flowchart LR
    Phone["Phone<br/>Tailscale app + Northstar PWA"] -- "WireGuard (tailnet only)" --> TS["Tailscale on Windows<br/>tailscale serve · HTTPS :443"]
    TS -- "http://127.0.0.1:8765<br/>+ X-Forwarded-* / Tailscale-User-*" --> Dash["Northstar dashboard<br/>(WSL, loopback only)"]
    Dash --> DB[("SQLite")]
    Dash -- "server-side only" --> LLM["Local model<br/>127.0.0.1:8081 (keyed)"]
```

* The dashboard still listens only on `127.0.0.1:8765`. Tailscale Serve is a reverse proxy on the same machine that
  accepts HTTPS from devices in your tailnet and forwards to that loopback port.
* The inference server (`8081`) and both SQLite databases are never proxied, never published, and never reachable from
  the phone. The phone talks to the dashboard, and the dashboard calls the model exactly as it does today.
* The web address is the same at home and away: `https://<mini-pc>.<tailnet>.ts.net`. On home Wi-Fi, Tailscale
  connects the phone to the mini PC directly when it can and uses a relay when it cannot. Accept the relay: do not
  change the router or firewall to improve direct connectivity (no port forwarding, no UPnP or NAT-PMP, no firewall
  workarounds).
* HTTPS is required. Browsers only allow installation and service workers on secure origins, and the sign-in cookie is
  `Secure`.

### Options considered

| Option | Verdict |
|---|---|
| **Tailscale Serve on the Windows host, proxying to `127.0.0.1:8765`** | **Recommended.** Tailnet-only, real HTTPS certificate, no widened dashboard listener (the dashboard stays on loopback; Serve adds private tailnet HTTPS on 443), no router change. Installing Tailscale itself changes Windows service and network configuration and needs approval. |
| Tailscale inside WSL | Not recommended. A second node tied to WSL's lifecycle and networking, and WSL still has to be kept running. |
| Tailscale Funnel, Cloudflare Tunnel, ngrok, router port forwarding | **Rejected.** Each exposes the application to the public internet. |
| Bind the dashboard to the LAN or tailnet address | Rejected. Widens the listener, adds certificate handling to the app and the Windows firewall. |
| Plain tailnet IP over HTTP | Rejected. WireGuard encrypts the traffic, but browsers will not install a PWA or run its service worker without HTTPS. |

Tailscale references (check them again at setup time; commands and console wording change):
[Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) ·
[Enabling HTTPS](https://tailscale.com/docs/how-to/set-up-https-certificates)

Source-only compatibility check: in the released Tailscale v1.106.7 (the December 16 release), the Serve HTTPS proxy
preserves the `Host` header and sets `X-Forwarded-Host`, `X-Forwarded-Proto` and `X-Forwarded-For`, which is what
Northstar's private-host policy validates
([`ipn/ipnlocal/serve.go`](https://github.com/tailscale/tailscale/blob/v1.106.7/ipn/ipnlocal/serve.go), blob
`de548356a0c2858c1c4059dc8ae8859cbfe1ad3d`). This comes from reading that source. It has **not** been tested on a
real tailnet, and later versions may behave differently, so re-verify at setup time.

## Security model

| Concern | How it is handled |
|---|---|
| No public exposure | The dashboard listener is loopback-only. Serve adds a tailnet-only HTTPS endpoint on 443. Funnel is never used and must be verified off. |
| HTTPS | Certificate issued for the machine's `*.ts.net` name by Tailscale; `Strict-Transport-Security` is sent only on private-host responses; the session cookie is `Secure`. |
| Authentication | Unchanged: a one-use link valid for 3 minutes is exchanged for a 30-day `HttpOnly; Secure; SameSite=Strict` cookie. **Tailscale identity headers never create a session.** |
| Host / Origin / CSRF | A private request is accepted only under a `*.ts.net` host that **you configured**, and only if the proxy context is consistent (HTTPS, matching `X-Forwarded-Host`, a single tailnet source address, no unexpected proxy headers). A *loopback* request that carries any forwarding header is rejected, so a local process cannot impersonate the proxy. The expected `Origin` is derived from the accepted Host, never from a header. CSRF tokens and the existing session checks are unchanged. A rejected request (401, 403, 413, 415) is answered even while the client is still sending its body: the server drains it briefly (at most 3 seconds and 10 MiB) before closing, so the phone shows "Session ended" instead of a network error. |
| Optional account allowlist | `tailscale_users` limits access to named Tailscale logins, in addition to the application sign-in. |
| Résumé downloads and private career data | Same authenticated, `Cache-Control: no-store` routes as on desktop. The service worker never handles them. |
| Data on the phone | The service worker keeps an **exact allowlist of public assets** (icons, mark, offline page) and nothing else. It never stores pages, API responses, chat, approvals or downloads. No IndexedDB and no offline copy of your jobs. `localStorage` holds only the theme choice. Signing out clears the cookie. When the result-management change is present, it keeps one opaque, short-lived undo token in `sessionStorage` for the current tab (no job data); the phone layout adds nothing of its own to storage. |
| Offline | Opening the app offline shows a notice, never a stale private page. Writes attempted offline fail visibly with "Nothing was saved or sent." and are never queued or replayed. |
| Lost phone | `job_dashboard.py --revoke-sessions` ends every browser session; remove the device from the Tailscale admin console. |

The operating system can still snapshot the screen for the app switcher, and a downloaded résumé lives in the phone's
file storage until you delete it. Use a device passcode, and delete downloaded résumés you no longer need.

## What works on the phone

The phone layout is a native-style shell (app bar, bottom tabs for **Search · Saved · Pipeline · Chat · More**, and a
**More** sheet) over the same views as desktop. At 850 px and narrower the phone layout applies; wider screens keep the
desktop layout unchanged. Tablets in portrait use the phone layout.

| Capability | Where |
|---|---|
| Current results, fit scores and qualification evidence | **Search**; tap a posting for a full-screen detail with *Why this score* |
| Filtering | Search box, status chips and **Filters** (work arrangement) |
| Watchlist | **Saved** tab; *Save to watchlist* on any posting |
| Tailored résumés: review and download | Posting detail, and **Résumés** under **More** |
| Application and interview status | **Pipeline** |
| Chat with Northstar | **Chat** (composer stays above the tab bar) |
| Scheduled searches and source health | **Schedule & agents** and **Source health** under **More** |
| Dismiss, archive, restore, clear results | Provided by the result-management change; the phone layout reuses its controls and its confirmation and undo (see *Managing results on the phone* below) |
| Review and approve application drafts | Provided by the application-review change (**Application review** under **More**). The phone never submits an application: approval is not "Applied", and real submission stays disabled until that feature enables it. Approval needs the on-screen *Review before approval* list (résumé headline, unverified claims and free-text answers) to be acknowledged for that exact snapshot; the phone neither pre-ticks nor synthesises that acknowledgement, and a flagged contradiction (a specific management claim against an explicit verified negative) cannot be acknowledged away. The review, answers, hand-off packets and approvals are sensitive responses and are never cached by the app or its service worker |

If the two features in the last rows are not merged into your installation, those controls simply do not appear; the
mobile layout detects them rather than depending on them.

### Managing results on the phone

When the result-management change is present, the phone presents its original controls differently; it adds no
business logic and calls the same endpoint with the same session, Origin and CSRF checks.

* Every posting row has a 44 px selection checkbox. Selecting one or more rows opens a bar above the tab bar with the
  count and **Clear**, **Dismiss**, **Archive** and **Restore**. These press the original bulk buttons, so the same
  confirmation (the browser's own dialog) appears for multiple results and declining changes nothing.
* The outcome appears as a snackbar with **Undo** while an undo is available. Dismissing, archiving or restoring from
  inside an open posting returns you to the list and updates it.
* **Filters** includes a *Result view* row of chips: Active, Dismissed, Archived, Applied and Cleared results. Cleared
  results are hidden, not deleted, and can be restored from the Cleared view.
* The optional dismissal reason, **Select visible results** and **Clear Results** sit behind **Manage results** so the
  postings stay on screen.

Résumé links (Word, PDF preview, Compare with master) are 44 px buttons on phones; on desktop they are unchanged.

### Confirming application history on the phone

When saved postings are waiting only on unknown or possible application history, the Search view shows a collapsed
**Confirm application history** panel above the lists. It ranks them (provisional APPLY first, then fit score), and shows ten at a time.
The ranking is **provisional saved evidence, not eligibility**; a row says when it was scored by an older engine.

* **Check saved evidence** reads the local ledger, lifecycle and saved Gmail candidate index for that posting; it does
  not contact Gmail. It shows at most ten message matches and ten role-level records, plus counts and incomplete-data
  warnings. Exact posting links, labeled requisition IDs with employer names, aliases, titles and role-level matches
  are leads, not proof; check the
  original record. Missing or unmatched evidence is never proof that you did not apply.
* For each posting: open the employer's posting, tick *I checked my own application history for this exact
  requisition and I have not applied*, then tap **Confirm not applied**. The button stays disabled until the box is
  ticked, and every confirmation is a separate tap. There is no confirm-all.
* It calls the existing review action, so the server still refuses when it finds a confirmed or possible earlier
  application, and the phone shows that message and clears the tick. Nothing is applied, emailed or submitted.
* If your own records establish you applied for that exact requisition, use the separate **Record applied**
  attestation. This records your confirmation; it does not send an application.
* Recommendations update after you reload. The panel stores nothing on the phone.

### Application review on the phone

**More → Application review** shows the queue only after you tap **Load queue**. It reports what the feature can
really do: manual confirmation requires the employer's receipt and the exact submitted snapshot, and there is no
built-in submission. Emergency stop is always reachable. The draft's résumé comes from an authenticated, uncached
route; nothing from the queue is stored on the phone.

## Production setup (requires approval)

Every step in this section changes the mini PC or your tailnet and **must be approved before it is run**. Do it after
the initial reliability window, never in the middle of a search cycle. Nothing here is automated by this repository.

### Prerequisites

* The mini PC is signed in to a Tailscale account you control, or you are willing to create a free personal tailnet.
* The phone can install the Tailscale app and sign in to the same tailnet.
* WSL and the dashboard are kept running as they are today. The dashboard unit is enabled, but user lingering is
  **off**: a logon-triggered Windows task keeps WSL running, so Northstar returns after a reboot only once you sign in
  to Windows (see "Startup after a reboot" in `guide.md`).
* Windows reaches WSL's loopback listener through WSL's `localhost` forwarding. `Start-Northstar.ps1` already relies on
  this when it opens the dashboard in the Windows browser. To confirm, from Windows PowerShell:
  `curl.exe -s -o NUL -w "%{http_code}" http://127.0.0.1:8765/connect` should print `200`.

### 1. Tailnet settings (admin console)

1. **Rename the machine** to something that reveals nothing about you (for example `northstar-pc`).
   HTTPS certificates are logged in public Certificate Transparency ledgers, which publish the machine name.
2. On the **DNS** page, enable **MagicDNS**, then under **HTTPS Certificates** choose **Enable HTTPS**.
3. In the access policy, allow only your own phone(s) to reach the mini PC, and only on TCP 443. Declare each device
   under `hosts` using its actual Tailscale IP address from the admin console (the addresses below are placeholders),
   then refer to those aliases. Do not paste this blindly, and do not overwrite unrelated tailnet policy; add or edit
   only what you need:
   ```json
   {
     "hosts": {"northstar-pc": "100.64.0.10", "my-phone": "100.64.0.20"},
     "acls": [{"action": "accept", "src": ["my-phone"], "dst": ["northstar-pc:443"]}]
   }
   ```
   Access rules only add permissions. If the policy already contains a broad rule (the default allow-everything rule,
   a wide group, tag or autogroup rule, or a `grants` entry) that lets other devices reach the mini PC, it still
   applies after you add the narrow rule, so other devices could still reach port 443. Review the entire policy,
   narrow or remove any overlapping rule with care for what else depends on it, and use the access-control editor's
   test or preview to confirm that only your phone(s) can reach `northstar-pc` on 443. If your tailnet uses `grants`
   rather than `acls`, express the same restriction as a grant.
4. Make sure the policy does **not** grant the `funnel` node attribute to the mini PC.
5. Turn on multi-factor authentication at your identity provider, and consider disabling key expiry for the mini PC
   so it does not drop off the tailnet.

### 2. Install Tailscale on Windows

Install Tailscale on the **Windows host** (not inside WSL), sign in, and enable *Run unattended* so it keeps working
when nobody is signed in. Northstar needs no application-port openings and no router forwarding: Serve connects to the
dashboard over loopback. **Do not open port 8765 or 8081 in the firewall or forward them on the router.** Installing a
VPN changes Windows service and network configuration (it adds a service and a virtual network adapter, and the
installer may manage firewall entries of its own). Any installer-managed firewall change needs the same approval as the
rest of this setup; this guide has not observed what the installer changes. If connections are relayed rather than
direct, accept that instead of adding firewall, router, UPnP or NAT-PMP workarounds.

### 3. Tell Northstar which private host to trust

Create `private-access.json` in the application folder (`~/job-search-agent`). It is owner-only and git-ignored:

```json
{"hosts": ["northstar-pc.tail1234.ts.net"], "tailscale_users": ["you@example.com"]}
```

```sh
chmod 600 ~/job-search-agent/private-access.json
systemctl --user restart ed-private-job-dashboard.service
```

`hosts` holds the exact MagicDNS name (up to four); `tailscale_users` is optional (up to eight Tailscale logins; it
does not work for tagged devices, which carry no identity headers). The same values can instead come from the
`NORTHSTAR_TRUSTED_HOSTS` and `NORTHSTAR_TAILSCALE_USERS` environment variables. An invalid file stops the dashboard
from starting, rather than silently falling back to a different policy. Restarting the dashboard is a production
change and needs approval.

### 4. Start Serve (tailnet only)

From an administrator PowerShell on Windows:

```powershell
tailscale serve --bg --https=443 http://127.0.0.1:8765
tailscale serve status
tailscale funnel status
```

`serve status` must show the tailnet URL proxying to `http://127.0.0.1:8765` and `funnel status` must show nothing
public. Never run `tailscale funnel`.

### 5. Install and sign in on the phone

Follow [Install on iPhone](#install-on-iphone-ios) or [Install on Android](#install-on-android) below. To create the
one-use sign-in link on the mini PC (in Ubuntu):

```sh
cd ~/job-search-agent && .gmail-venv/bin/python job_dashboard.py --phone-link
```

The link is valid for 3 minutes, works once, and should not be shared or pasted into chat or email.

### Verify

* From the phone with Tailscale **on**: the address loads the Northstar sign-in page over HTTPS.
* From the phone with Tailscale **off**, or from any device outside the tailnet: the address does not load.
* `https://<host>:8081/` and `https://<host>:8765/` do not respond.
* A signed-out request to `/api/profile` returns `401`, and so do the résumé download routes (`/resume-file`).
* `python check_northstar_mobile.py` on a developer machine (synthetic data) still passes.

### Roll back

```powershell
tailscale serve reset
```

Then delete `private-access.json`, restart the dashboard unit, and run `job_dashboard.py --revoke-sessions`.
With no private host configured the dashboard is back to loopback-only.

## Install on iPhone (iOS)

Use **Safari**, the route this layout and its install guidance are built around.

1. Install **Tailscale** from the App Store and sign in to your tailnet. Leave it connected.
2. In Safari open `https://<mini-pc>.<tailnet>.ts.net/`. You will see the Northstar sign-in page.
3. Tap **Share** → **Add to Home Screen** → **Add**. The Northstar star icon appears on the Home Screen.
4. Open **Northstar** from the Home Screen.
5. On the mini PC run `job_dashboard.py --phone-link`, copy the link to the phone (a private note to yourself, for
   example), and paste it into the **Sign-in link** box in the app, then tap **Sign in**.

A Home Screen app keeps its own cookies, separate from Safari. That is why the link is pasted into the installed app
rather than opened in Safari. After sign-in, **More** also shows the *Add to Home Screen* instructions on iOS until the
app is installed.

## Install on Android

Use **Chrome**.

1. Install **Tailscale** from Google Play and sign in to your tailnet. Consider Android's *Always-on VPN* setting for
   it so the phone stays connected.
2. In Chrome open `https://<mini-pc>.<tailnet>.ts.net/`.
3. Sign in first: tap the one-use link from `--phone-link`, or paste it into the **Sign-in link** box.
4. Open **More → Install Northstar on this device**. If the button is not offered, use Chrome's menu →
   **Install app** / **Add to Home screen**.
5. Open **Northstar** from the launcher. If it asks you to sign in again (installed apps may not share the browser's
   cookies), paste a fresh `--phone-link` link into the **Sign-in link** box.

## Using it

* **Sign out:** **More → Sign out of this device**. This ends the session on the mini PC and clears the cookie.
* **Opening the app offline:** you get an offline notice and a **Try again** link. No job data is stored on the phone.
* **Session length:** 30 days, as on desktop. Re-pair with `--phone-link` when it expires.
* **Lost or replaced phone:** run `--revoke-sessions` on the mini PC and remove the phone from the Tailscale admin console.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| The address will not load | Tailscale is off on the phone, the mini PC or Tailscale is asleep or signed out, or `tailscale serve status` shows nothing. |
| *Invalid host* or *This request did not arrive through the private HTTPS proxy* | The machine's name is not in `private-access.json`, or the request did not come through Serve (for example a direct connection to port 8765). |
| *This Tailscale account is not allowed to open Northstar* | The signed-in Tailscale login is not in `tailscale_users`. |
| Pairing link rejected | It expired (3 minutes) or was already used; issue a new one. |
| Install option missing | The page is not served over HTTPS, or the browser is not Safari (iOS) or Chrome-family (Android). |
| Repeatedly returned to sign-in | The session expired or was revoked. |

## Limitations

* **No physical device validation.** The layout, navigation, install metadata, service worker, pairing and storage
  behaviour were exercised in desktop Chromium emulating iPhone, Android and tablet viewports and user agents. Home
  Screen installation on a real iPhone or Android phone, iOS Home-Screen storage isolation, file downloads from an
  installed iOS app, Tailscale reachability from a phone and the real certificate chain have **not** been verified.
* **Tailscale is not installed, and no tailnet, ACL, certificate or Serve configuration has been verified**; the steps
  above are a recommended design checked against Tailscale's current documentation, not a tested deployment.
* Offline mode is a notice only. There is deliberately no offline job list, and nothing is queued.
* Push notifications, background sync and badges are not implemented: they would require storing or sending private
  data outside the mini PC.
* The OS app switcher may capture the screen. Downloaded résumés stay in phone storage until deleted.
* Tailscale Serve identity headers are unavailable for tagged devices, so `tailscale_users` cannot restrict them.
* **Networking is unvalidated.** The Tailscale Serve behaviour cited above comes from reading Tailscale's released
  source, not from a real tailnet. Direct versus relayed connectivity, ACL behaviour, certificate issuance, and whether
  the Windows installer changes firewall or network settings are all unverified. Production setup stays
  approval-gated; nothing in this guide has been applied to the mini PC.

## For developers

```sh
python -m unittest test_private_access test_pwa test_mobile_ui          # policy, service worker, structure
python -m unittest test_dashboard_rejections                            # rejected POSTs reach the client
python -m unittest test_mobile_browser                                  # real browser; skips without Playwright
python -m unittest test_mobile_integration                              # result controls and Application review; skips if those modules are absent
python check_northstar_mobile.py out/                                   # screenshots of every view at every size
```

Local browser tests need Playwright and an available Chromium-family browser; they skip when developer tooling is
absent. The official Ubuntu CI installs pinned Playwright 1.66.0 and Chromium and requires a real headless launch
before the full suite, so missing browser tooling fails CI instead of silently skipping coverage. All browser tests
use synthetic data and a throwaway loopback server.
The profile editor loads from `/api/profile` after hash navigation. Browser layout checks wait for the visible
`.profile-form`, not just the visible section or selected tab; a held-response regression verifies this readiness
boundary without relaxing the nonempty-field or 16 px font assertions.
Phone code lives in `mobile_ui.py`; installation metadata and the service worker in `pwa.py`; the private-host policy
in `private_access.py`.
