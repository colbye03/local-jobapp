# Northstar

Northstar is a single-user, local-first job-search workspace for a mini PC running Ubuntu (WSL on Windows is supported). It screens public employer listings, keeps the evidence for location and annual base pay, scores each posting against your own résumé evidence, drafts tailored two-page Word résumés from approved masters, and tracks every application in an auditable history. It **never submits an application** and never sends email without a fresh, explicit approval.

Private data stays on your machine unless you explicitly share it yourself: résumés, Gmail data, chat history, databases and the language model. See [`docs/status.md`](docs/status.md) for an honest account of what is built, what was verified, and what is still missing.

## What it does

| Area | Summary |
|---|---|
| Discovery | Candidate-driven queries across a configurable employer/ATS registry: Greenhouse, Lever, Ashby, Workday and SmartRecruiters adapters, plus Amazon, Apple, Microsoft, Snowflake, optional Remotive and Gmail alerts. Unknown employers and industry peers are probed with a bounded budget and added as unverified. Per-source results, platform access states, failures and carried-forward postings are reported; LinkedIn/Indeed Gmail alerts are indirect, never complete board coverage. |
| Missed-run recovery | Per-source persistent watermarks (last attempt, last success, last completed window, counts, failure reason, freshness) and an overlapping lookback window, so a failed 12 PM run is covered by the 5 PM run. Missed scheduled runs are shown on the **Agents** view. |
| Job-fit scoring | An explainable 0–100 score over seven weighted, configurable categories, citing your résumé evidence, separating verified facts from assumptions, and classifying each posting as `APPLY`, `MAYBE`, `SKIP`, `ALREADY APPLIED` or `NEEDS VERIFICATION`. Hard exclusions are separate from weighted preferences; undisclosed pay is kept for review. The default minimum to recommend is 70. |
| Résumé generation | Four master résumé tracks (architecture, solutions architecture/presales, data engineering, applied AI). Tailoring only reuses text that already exists in your own résumés, keeps formatting byte-identical, renders through LibreOffice, and refuses to offer a document unless it is exactly two pages and passes the factual and formatting audit. |
| Candidate profile | Preferred roles, employers, pay targets, locations, work arrangement, disqualifiers, scoring weights and track choices are edited in the app and validated server-side; no source changes needed. |
| Local model | Optional persistent `llama.cpp` service (`llm_server.py`) on loopback with an API key, a request queue that prioritises interactive requests, response caching and per-call metrics. It sleeps when idle. |
| Application lifecycle | Thirteen statuses from *Discovered* to *Offer received*, with an append-only history. Only you can record *Applied*, *Withdrawn* or *Offer received*, and a confirmed applied requisition is never recommended again. |
| Result management | Individual/bulk dismissal, archive and restore, multi-selection, confirmation and undo. Clear Results reversibly hides filtered active employer results without deleting records. SQLite remembers dismissals across rediscovery; only material employer-posting changes or your explicit reconsideration bring them back. Active, dismissed, archived, applied and cleared views keep application history separate. |
| Application preparation and approval | Assisted by default: explicit candidate and master/template verification, factual tailored résumés, read-only Greenhouse question discovery for eligible saved postings, supported local answer preparation, individual/bulk exact-snapshot approvals, historical manual receipt confirmation and append-only submitted snapshots. Sensitive and unsupported questions need explicit review; legal attestations remain unresolved and block approval. No real employer form-filling/submission integration is installed (Greenhouse submission needs an employer-issued API key); autonomous submission remains locked. See [`docs/application-agent.md`](docs/application-agent.md). |
| Analytics and feedback | Funnel, exclusion reasons, compensation, response times, sources, résumé versions and skills; your feedback produces *proposed* scoring adjustments that you approve. Authoritative career facts are never changed by model output. |
| Operations | A systemd timer (8 AM, noon, 5 PM Central), a loopback-only dashboard with one-use browser sign-in and CSRF protection, a daily backup, and a CI workflow. |

## Set up a clean installation

Use Ubuntu with systemd enabled and Python 3.12 or newer (the suite is tested on 3.12 and 3.14). Extract this source into `~/job-search-agent`; the provided systemd units expect that path. Keep the installation directory private. Run these commands in Ubuntu:

```sh
cd "$HOME/job-search-agent"
chmod 700 .
umask 077
python3 -m venv .gmail-venv
.gmail-venv/bin/python -m pip install -r requirements-gmail.txt
mkdir -p resumes/examples
[ -e mini-pc-job-search-report.md ] || cp docs/guide.md mini-pc-job-search-report.md
```

Résumé page counts and PDFs need LibreOffice. `docx_render.py` looks for it in this order: the `NORTHSTAR_SOFFICE` environment variable, a portable Windows copy at `/mnt/c/Users/<you>/northstar-tools/lo/program/soffice.exe` (what the reference mini PC uses), then `soffice` or `libreoffice` on `PATH` (for example `sudo apt install libreoffice`). Without it the engine refuses to offer a résumé it cannot page-count. Then run the tests and a first employer-only search:

```sh
.gmail-venv/bin/python -m unittest discover -q
.gmail-venv/bin/python market_intel.py
.gmail-venv/bin/python job_product.py --run --employers-only
```

The last command fetches public employer postings and does not contact Gmail or Remotive. It can run without the model, but model reviews will be unavailable. An incomplete source or unclear evidence is not a negative result about an employer or role.

### Résumé masters

Put your own `.docx` résumés in `resumes/examples/` (see `MASTER_SEEDS` in `resume_engine.py` for the file names it looks for), then:

```sh
.gmail-venv/bin/python resume_engine.py status          # which masters exist
.gmail-venv/bin/python resume_engine.py build-masters   # derive missing masters from your examples
```

The masters are *derived* from your examples and are marked unverified until you replace them with your own approved files. The engine understands a specific layout (centered name, headline and contact lines, a summary, a skills table, dated "Company - Role | dates" entries) and **refuses, without altering anything**, any document whose layout it does not recognise.

## Local model

Use a compatible CPU build of [llama.cpp](https://github.com/ggml-org/llama.cpp) and a Q4_K_M GGUF from [Qwen2.5-3B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF). Put the files where `local_inference.py` expects them:

- Runtime: `~/local-llm-benchmark/runtime/llama-b13697/` (`llama-completion` and `llama-server`)
- Model: `~/local-llm-benchmark/models/qwen-3b.gguf`
- Bundled libraries, if needed: `~/local-llm-benchmark/deps/usr/lib/x86_64-linux-gnu/`

The runtime and weights are not included in this source release. Chat and model-assisted excerpt review use local inference, not a paid model API. `benchmark_inference.py` compares the persistent server with one-shot processes on your own saved prompts without printing job text. A larger model is not assumed to be better: benchmark it on your workload first.

### Optional manual external review

`managed_review.py` is an opt-in, manual comparison for a saved `HOLD` that already has a local model review. It shows the exact posting and résumé excerpts before requiring a provider-specific handoff confirmation. Only then may you copy that text to your separately authorized Codex or Copilot interface, paste back its JSON, and separately acknowledge the source-checked comparison:

```sh
python3 managed_review.py --report latest-search.json --job-key 'exact-job-key' --provider copilot
```

This tool has **no provider transport**, does not authenticate or send data, cannot verify which provider produced a pasted response or measure its usage, and is never run by the scheduler. Check provider terms, privacy, usage limits and costs before sharing; do not share candidate data without specific authorization for that provider and data. It does not change any records, recommendations, vetoes or application decisions. The report is a saved snapshot, not a fresh eligibility check; the tool checks saved local excerpts against that snapshot but cannot independently establish their origin or that local inference generated them. Source-matched excerpts are not proof of qualifications. Unsupported claims and attestations remain unresolved.

## Start and schedule Northstar

```sh
cd "$HOME/job-search-agent"
mkdir -p "$HOME/.config/systemd/user"
install -m 600 ed-private-job-dashboard.service ed-northstar-llm.service \
    "$HOME/.config/systemd/user/"
systemctl --user link "$PWD/ed-private-job-search.service" "$PWD/ed-northstar-backup.service"
systemctl --user daemon-reload
systemctl --user enable --now ed-private-job-dashboard.service ed-northstar-llm.service
systemctl --user enable --now "$PWD/ed-private-job-search.timer" "$PWD/ed-northstar-backup.timer"
loginctl enable-linger "$USER"
```

On Windows, run `Start-Northstar.ps1` to start the dashboard and open its one-use browser sign-in. Alternatively, in Ubuntu run `.gmail-venv/bin/python job_dashboard.py --sign-in-link` and open the resulting URL in the Windows browser on that same machine. Do not share the sign-in URL. The dashboard listens only on `127.0.0.1:8765`.

The search timer runs three cycles a day at 8 AM, noon and 5 PM Central, with a systemd timeout that exceeds the worst-case total of every stage timeout so a running stage is never killed. Authorize the optional Gmail connector first if you want email stages to succeed. The machine and WSL must be running; the timer does not wake a sleeping machine, but a missed slot is detected and its coverage is recovered by the next successful run.

## Use it from your phone

The dashboard is an installable Progressive Web App with a phone layout (bottom tabs, full-screen posting detail, touch-sized controls) that reuses the same backend, database and local model. The recommended private route is Tailscale Serve over HTTPS to the loopback dashboard: no public exposure and no router port forwarding. Nothing is enabled by default; with no configuration the dashboard accepts only `127.0.0.1` and `localhost`. See [`docs/mobile-access.md`](docs/mobile-access.md) for the design, the approval-gated setup, and iPhone and Android installation. `python check_northstar_mobile.py` screenshots every view at phone, tablet and desktop sizes using synthetic data.

## Backups

`backup_northstar.py` captures code, both SQLite databases (consistent snapshots), JSON state, résumés, the installed systemd units and the model identity into one hash-verified, owner-only archive, daily at 03:30 Central. See [`docs/backup-and-recovery.md`](docs/backup-and-recovery.md) for restoring a complete installation.

To stop `search-history.sqlite3` growing by megabytes per run, each search run shortens saved reports older than
7 days (never the newest 8) to each job's identity, verdict and pay plus each source's outcome. No run is deleted.

## Measure recommendation accuracy

`python eval_labels.py sample` draws 120 saved postings, spread across APPLY, MAYBE, needs-review and SKIP, into the
private `eval/labels.csv`. Northstar's verdict is hidden. Label each row APPLY, MAYBE or SKIP (for a SKIP, optionally
`location`, `clearance`, `travel`, `pay`, `role`, `level` or `other`), then run `python eval_labels.py score`. It
re-screens the same postings with the current rules and reports weighted APPLY precision, recall among retrieved
postings, hard-requirement errors and every disagreement. It exits 0 only at 90% precision, 75% recall among retrieved
postings and no hard errors. The labels and postings stay on your machine; CI tests only the harness.

That score covers only postings Northstar already retrieved. Whether it finds the postings that exist is a separate
measurement: `python discovery_recall.py template` writes a private `eval/known-postings.csv`; add postings you know are
live and relevant (URL, or company with title or requisition id), then run `python eval_labels.py recall`. It reports
how many were retrieved and recommended, with a 95% interval, and why each missed one was missed (employer not in the
registry, board disabled or only partly read, no board API, or read but not matched). A similar-but-not-identical title
is listed for you to confirm and never counted as found. A short list gives a wide interval, and postings you happened
to find are a convenience sample, so the figure is an estimate for postings like those, not for the whole market.

## Optional Gmail integration

Create your own Google OAuth desktop client for the Gmail API. Keep its configuration at `gmail-personal-client.json` in the app folder, owner-readable only. Run `.gmail-venv/bin/python gmail_reader.py --authorize` to approve read access. Gmail alert links are not direct LinkedIn or Indeed job-board results, and alert coverage is never presented as comprehensive coverage of either site.

Gmail sending uses a separate consent flow: `.gmail-venv/bin/python report_email.py --authorize`. Consent only connects the account. A send requires a fresh approval of the exact guide in the **Gmail** view, and can only go to the same verified Gmail account. Uncertain results are not retried automatically.

## Continuous integration

`.github/workflows/ci.yml` runs the full test suite on Ubuntu with Python 3.12 and 3.14 without any private data or credentials, and fails the build if a résumé, database, token, key, model file or backup archive is ever tracked. It preserves the `main` and `northstar-phase2-integration` triggers and supports manual dispatch. The ephemeral runner installs Playwright 1.66.0 and Chromium and requires a successful headless launch before testing, so browser regressions cannot silently skip for missing tooling. Nothing is installed on the production machine by this workflow.

## What is not in this release

No credentials, OAuth client configurations, résumé files, email or chat history, SQLite databases, search results, personal requirements, machine access tooling, backups or model binaries are included. Keep those on the mini PC; do not commit them to Git. `docs/guide.md` is a generic starter guide, not an operational snapshot. The live copy used by the app, `mini-pc-job-search-report.md`, is ignored by Git.
