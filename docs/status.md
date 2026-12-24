# Northstar: status, evidence and known gaps

This page is meant for a reviewer. It states what exists, how it was checked, and what is **not** done. It does not claim a numeric score.

Reference deployment: a GMKtec M6 Ultra mini PC, Ubuntu on WSL, CPU-only inference. Everything below that mentions "live" ran there.

## Evidence you can reproduce

```sh
pip install -r requirements-gmail.txt
python -m unittest discover -v     # 328 tests; no private data, credentials, network or model required
```

* The suite passes on Python 3.14 (Windows, and Linux on the mini PC) and on Python 3.12 (Linux, clean virtual environment with only `requirements-gmail.txt`). On Windows with Python 3.12 (not a supported target), two dashboard tests fail: one is a confirmed missing `os.fchmod` (Windows only gained it in Python 3.13); the other is a dropped HTTP connection in the dashboard test that was not investigated further.
* 13 tests skip on Windows (Linux file locks and POSIX file modes) and run on Linux.
* `.github/workflows/ci.yml` runs the suite on 3.12 and 3.14 and fails if a résumé, database, token, key, model or backup archive is tracked.
* The suite uses recorded fixtures and fakes for employer sites, Gmail, LibreOffice and the model. **There are no contract tests against the live employer sites**, so a changed upstream format is caught by the live run, not by CI.

## Roadmap status

| Item | Status | Evidence and caveats |
|---|---|---|
| P0 Explainable job-fit scoring | Implemented | `job_fit.py`: 0–100 over seven weighted categories, résumé evidence cited, verified facts separated from assumptions, five recommendation classes, hard exclusions separate from preferences, undisclosed pay retained, previously applied requisitions blocked. Weights and the 70 threshold are configurable. **Not calibrated against real outcomes:** the ledger holds no confirmed applications or interviews yet, so weights are the specification's starting points. |
| P0 Résumé generation | Implemented, masters unverified | `resume_engine.py`, `docx_render.py`. Four masters are *derived* from résumés the owner supplied. Live check: 7 postings spanning all four tracks produced exactly two-page documents that passed the audit (identical formatting, only text already present in the supplied résumés, no divider lines). The approved GovCIO template was not available, so formatting parity with it is **unverified**: the derived masters differ in name and heading size because they derive from different example files. Résumés for internal-Microsoft postings need an entry whose text is not in the supplied résumés and are refused until it is supplied. |
| P0 Missed-run recovery and watermarks | Implemented | `source_watermarks.py`: per-source last attempt/success/window/checkpoint/counts/failure/freshness, overlap lookback, bounded retries, missed slots shown on the Agents view, systemd timeout verified (by test) to exceed the worst-case sum of stage timeouts. Verified by simulated failures including DST. First live cycle with it recorded: 304 postings in 7 min 46 s. A real missed slot has **not** yet been observed live. |
| P0 Discovery coverage | Partial | See the table below. |
| P1 Candidate profile | Implemented | `candidate_profile.py`: validated, owner-only file, editable in the app. |
| P1 Persistent local inference | Implemented | `llm_server.py`, `local_inference.py`: loopback llama.cpp server, API key, interactive-priority queue, response cache, per-call metrics, idle sleep (900 s). On the reference machine, the mean on representative saved prompts was 4.7 s against 11.7 s for one-shot processes. A 7B model was benchmarked and **not** adopted after it produced an incorrect location claim. |
| P1 Application lifecycle | Implemented | `application_lifecycle.py`: 13 statuses, append-only history, only the user can record Applied/Withdrawn/Offer received, re-applying blocked. Live: 304 postings tracked, none yet shortlisted or applied. |
| P1 Analytics | Implemented, little data | `career_analytics.py`. Most panels are sparse until applications and outcomes exist. |
| P1 Feedback loop | Implemented | `feedback_loop.py`: feedback produces *proposed* scoring adjustments that the user approves; career facts are never modified automatically. |
| P2 Interview agent | **Not started** | |
| P2 Career knowledge base | **Not started as specified** | The résumé engine reads a corpus of verbatim bullets from the user's résumés, but there is no searchable accomplishment store with provenance fields. |
| Semantic matching (embeddings) | **Not implemented** | Matching is keyword and evidence based. |
| Observability | Partial | Cycle, source-run and inference-call records live in SQLite and the dashboard. No structured JSON logging or metrics export. |
| Backup and recovery | Implemented | See [`backup-and-recovery.md`](backup-and-recovery.md). A real backup (123 files) was verified, restored to a scratch directory, compared file by file and database by row count, and the full suite then passed from the restored copy. Backups are on the same machine until copied elsewhere. |
| Frontend | Implemented | The redesigned UI plus pipeline, analytics, profile and operations views were exercised in a real browser (desktop and mobile widths). That check is a manual script, **not part of CI**. |

## Discovery coverage today

| Source | State |
|---|---|
| Amazon, Apple, Snowflake | Direct employer sources |
| Microsoft | Direct; rate-limited by the employer. A per-query isolation and cool-down fix is deployed but **not yet observed on a live run** |
| Greenhouse, Lever, Ashby (configured boards) | Direct ATS boards |
| Remotive | Deferred by its usage guidance; reported as deferred, not as a failure |
| Gmail job alerts | Indirect. LinkedIn and Indeed appear **only** through alert emails and are never presented as complete coverage of either site |
| Google, Meta | No authorized public job API; not integrated |
| LinkedIn, Indeed (direct) | No authorized job-search API for this use; not integrated |
| Workday, SmartRecruiters, iCIMS | Not integrated yet |

The discovery engine is currently employer-driven, and some employers have dedicated queries while others have none. A candidate-driven redesign (employer registry, broader ATS support, per-source/employer/family metrics) is the next piece of work.

## Safety properties

* Never submits an application. Gmail sending requires fresh per-message approval and the send scope is not yet consented, so nothing has ever been sent.
* Dashboard listens on `127.0.0.1` only, with one-use sign-in links, session management and CSRF protection.
* No credentials, résumés, databases, chat history or model files are in the repository; a history scan found none.
* Screening rules are conservative: $170K minimum base, about $190K target, bonus/equity/OTE do not count as base, a generic "Remote" label does not prove Texas eligibility, and a shortlist is not a recommendation.

## Other known limitations

* The résumé engine understands one layout and refuses documents it does not recognise.
* The remaining roughly 7 MB of the dashboard page is full job descriptions and résumé evidence per posting, which is acceptable locally but would need pagination at larger scale.
* `job_validation.py` does not match a travel requirement phrased "travel up to 50%." (trailing punctuation).
