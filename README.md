# Northstar

Northstar is a single-user job-search workspace for a Windows mini PC running Ubuntu under WSL. It screens public employer listings, preserves evidence for location and annual base pay, and keeps a local watchlist, search history, and chat. It never submits applications.

## Set up a clean installation

Use Ubuntu with systemd enabled and Python 3.12 or newer. Extract this source into `~/job-search-agent`; the provided systemd units expect that path. Keep the installation directory private. Run these commands in Ubuntu:

```sh
cd "$HOME/job-search-agent"
chmod 700 .
umask 077
python3 -m venv .gmail-venv
.gmail-venv/bin/python -m pip install -r requirements-gmail.txt
mkdir -p resumes
[ -e mini-pc-job-search-report.md ] || cp docs/guide.md mini-pc-job-search-report.md
```

Place at least one readable `.docx` résumé in `resumes/` before the first search. The search needs local résumé text for its evidence comparisons. An example is not a verified master; résumé briefs are review aids, not tailored Word documents or fit scores.

```sh
.gmail-venv/bin/python -m unittest discover -q
.gmail-venv/bin/python market_intel.py
.gmail-venv/bin/python job_product.py --run --employers-only
```

The last command fetches public employer postings and does not contact Gmail or Remotive. It can run without the model, but model reviews will be unavailable. An incomplete source or unclear evidence is not a negative result about an employer or role.

Postings include exact rechecks for selected Greenhouse, Lever, AWS, and Snowflake sources. A generic remote label does not establish Texas eligibility, and a pay range without an explicit annual base is unverified. Expand a posting to compare its résumé evidence or download the requirement-by-requirement tailoring brief. In chat, select the posting and ask "Why is this job on hold?" for the saved screening reasons rather than a generated explanation.

## Optional local model

Use a compatible CPU build of [llama.cpp](https://github.com/ggml-org/llama.cpp) and a Q4_K_M GGUF from [Qwen2.5-3B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF). Put the executable and model at the locations expected by `model_review.py`:

- Executable: `~/local-llm-benchmark/runtime/llama-b13697/llama-completion`
- Model: `~/local-llm-benchmark/models/qwen-3b.gguf`
- Bundled libraries, if needed: `~/local-llm-benchmark/deps/usr/lib/x86_64-linux-gnu/`

Check `llama-completion --version` for the installed binary and use the same build's libraries. The runtime and weights are not included in this source release. Chat and model-assisted excerpt review use local inference, not a paid model API.

## Start and schedule Northstar

```sh
cd "$HOME/job-search-agent"
mkdir -p "$HOME/.config/systemd/user"
install -m 600 ed-private-job-dashboard.service ed-private-job-search.service \
    ed-private-job-search.timer "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now ed-private-job-dashboard.service
```

On Windows, run `Start-Northstar.ps1` to start the dashboard and open its one-use browser sign-in. Alternatively, in Ubuntu run `.gmail-venv/bin/python job_dashboard.py --sign-in-link` and open the resulting URL in the Windows browser on that same machine. Do not share the sign-in URL. The dashboard listens only on `127.0.0.1:8765`.

To enable three scheduled cycles a day at 8 AM, noon and 5 PM Central, run `systemctl --user enable --now ed-private-job-search.timer`. Authorize the optional Gmail connector first if you want email stages to succeed. Windows and WSL must be running; the timer does not wake a sleeping or powered-off machine.

## Optional Gmail integration

Create your own Google OAuth desktop client for the Gmail API. Keep its configuration at `gmail-personal-client.json` in the app folder, owner-readable only. Run `.gmail-venv/bin/python gmail_reader.py --authorize` to approve read access. Gmail alert links are not direct LinkedIn or Indeed job-board results.

Gmail sending uses a separate consent flow: `.gmail-venv/bin/python report_email.py --authorize`. Consent only connects the account. A send requires a fresh approval of the exact guide in the **Gmail** view, and can only go to the same verified Gmail account. Uncertain results are not retried automatically.

## What is not in this release

No credentials, OAuth client configurations, résumé files, email or chat history, SQLite databases, search results, personal requirements, machine access tooling, or model binaries are included. Keep those on the mini PC; do not commit them to Git. `docs/guide.md` is a generic starter guide, not an operational snapshot. The live copy used by the app, `mini-pc-job-search-report.md`, is ignored by Git.
