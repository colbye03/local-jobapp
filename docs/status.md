# Northstar: status, evidence and known gaps

This page is meant for a reviewer. It states what exists, how it was checked, and what is **not** done. It does not claim a numeric score.

Reference deployment: a GMKtec M6 Ultra mini PC, Ubuntu on WSL, CPU-only inference. Everything below that mentions "live" ran there.

## Evidence you can reproduce

```sh
pip install -r requirements-gmail.txt
python -m unittest discover -v
```

* The earlier suite passed on Python 3.14 (Windows, and Linux on the mini PC) and on Python 3.12 (Linux, clean virtual environment with only `requirements-gmail.txt`). The latest employer-evidence follow-up passed on Python 3.14.3 on Windows only; it has not been rerun on Linux. The application-agent increment was checked locally on Python 3.14/Windows with isolated synthetic data, not on the live mini PC. On Windows with Python 3.12 (not a supported target), two dashboard tests fail: one is a confirmed missing `os.fchmod` (Windows only gained it in Python 3.13); the other is a dropped HTTP connection in the dashboard test that was not investigated further.
* 13 tests skip on Windows (Linux file locks and POSIX file modes) and run on Linux.
* `.github/workflows/ci.yml` runs the suite on 3.12 and 3.14 and fails if a résumé, database, token, key, model or backup archive is tracked.
* The suite uses recorded fixtures and fakes for employer sites, Gmail, LibreOffice and the model. **There are no contract tests against the live employer sites**, so a changed upstream format is caught by the live run, not by CI.
* The result-management increment passed the complete **692-test suite, with 13 Windows skips**, on Python 3.14. Its 18 focused tests cover durable rediscovery, material/cosmetic changes, exact historical preservation, authenticated API controls, and a real local Edge UI flow including cleared-job restoration after refresh with an empty latest search. The optional browser test skips when local Playwright/Edge is unavailable; neither is a new production dependency. Desktop and mobile fixture screenshots were checked locally; this increment was not deployed or tested on the production mini PC.

## Roadmap status

| Item | Status | Evidence and caveats |
|---|---|---|
| P0 Explainable job-fit scoring | Implemented | `job_fit.py`: 0–100 over seven weighted categories, résumé evidence cited, verified facts separated from assumptions, five recommendation classes, hard exclusions separate from preferences, undisclosed pay retained, previously applied requisitions blocked. Weights and the 70 threshold are configurable. **Not calibrated against real outcomes:** the ledger holds no confirmed applications or interviews yet, so weights are the specification's starting points. |
| P0 Résumé generation | Implemented, masters unverified | `resume_engine.py`, `docx_render.py`. Four masters are *derived* from résumés the owner supplied. Live check: 7 postings spanning all four tracks produced exactly two-page documents that passed the audit (identical formatting, only text already present in the supplied résumés, no divider lines). The approved GovCIO template was not available, so formatting parity with it is **unverified**: the derived masters differ in name and heading size because they derive from different example files. Résumés for internal-Microsoft postings need an entry whose text is not in the supplied résumés and are refused until it is supplied. |
| P0 Missed-run recovery and watermarks | Implemented | `source_watermarks.py`: per-source last attempt/success/window/checkpoint/counts/failure/freshness, overlap lookback, bounded retries, missed slots shown on the Agents view, systemd timeout verified (by test) to exceed the worst-case sum of stage timeouts. Successful-source checkpoints now advance only after job rows, run report, JSON and Markdown are persisted; failed/partial outcomes remain recorded immediately. Covered by a simulated report-write failure and retry regression. A real missed slot has **not** yet been observed live. |
| P0 Discovery coverage | Implemented, not yet live-verified or deployed | Candidate search plans drive retrieval triage; a configurable seed/overlay registry supplies ATS boards, and a bounded probe can add unknown employers and peers as unverified. Per-run source metrics and LinkedIn/Indeed/Google/Meta access states are saved in the report and rendered in the existing coverage view. This branch has passed the local regression suite; live coverage and deployment are still unverified. |
| P1 Candidate profile | Implemented | `candidate_profile.py`: validated, owner-only file, editable in the app. |
| P1 Persistent local inference | Implemented | `llm_server.py`, `local_inference.py`: loopback llama.cpp server, API key, interactive-priority queue, response cache, per-call metrics, idle sleep (900 s). On the reference machine, the mean on representative saved prompts was 4.7 s against 11.7 s for one-shot processes. A 7B model was benchmarked and **not** adopted after it produced an incorrect location claim. |
| P1 Application lifecycle | Implemented | `application_lifecycle.py`: 13 statuses, append-only history, only the user can record Applied/Withdrawn/Offer received, re-applying blocked. Live: 304 postings tracked, none yet shortlisted or applied. |
| P1 Result management | Implemented, staging-only | `job_results.py`: separate SQLite visibility, stable requisition/ATS/URL aliases, local dismissal reasons, atomic bulk confirmation/undo and restoration. The existing UI has selection and active/dismissed/archived/applied/cleared filters. Clear Results hides filtered active employer results without deleting history; Cleared results remains available after refresh or reopening, even when the posting is absent from the latest search. Deterministic normalized employer evidence can reconsider dismissals; scores, run IDs, timestamps, formatting, carried-forward and aggregator copies cannot. Focused persistence/API regressions and a real headless Edge fixture exercise the flows; no production access or deployment was performed. |
| Application preparation/approval agent | Implemented locally; real submission unavailable | `application_agent.py`, `application_agent_ui.py`, `greenhouse_questions.py`: assisted default, explicit candidate and approved-master/template evidence gate, immutable résumé/answer snapshots, atomic approvals, duplicate reservation, uncertain-outcome preservation, manual/user-verified receipt recording, policy lockout and emergency stop. **Read-only Greenhouse question discovery** (documented anonymous GET, fixed host, no redirects/proxies/credentials, bounded, source-identity checked, immutable schema digest with approval invalidation) feeds local answer preparation; it was exercised only with synthetic fakes, never against a real employer. Isolated synthetic regressions and real headless dashboard checks passed; **no live form filling, real employer submission (Greenhouse POST needs an employer-issued API key) or independent autonomous validation**. Existing derived masters were not promoted to approved. See [`application-agent.md`](application-agent.md). |
| P1 Analytics | Implemented, little data | `career_analytics.py`. Most panels are sparse until applications and outcomes exist. |
| P1 Feedback loop | Implemented | `feedback_loop.py`: feedback produces *proposed* scoring adjustments that the user approves; career facts are never modified automatically. |
| P2 Interview agent | **Not started** | |
| P2 Career knowledge base | **Not started as specified** | The résumé engine reads a corpus of verbatim bullets from the user's résumés, but there is no searchable accomplishment store with provenance fields. |
| Semantic matching (embeddings) | **Not implemented** | Matching is keyword and evidence based. |
| Observability | Partial | Cycle, source-run and inference-call records live in SQLite and the dashboard. No structured JSON logging or metrics export. |
| Backup and recovery | Implemented | See [`backup-and-recovery.md`](backup-and-recovery.md). A real backup (123 files) was verified, restored to a scratch directory, compared file by file and database by row count, and the full suite then passed from the restored copy. Backups are on the same machine until copied elsewhere. |
| Frontend | Implemented | The redesigned UI plus pipeline, analytics, profile and operations views were exercised in a real browser (desktop and mobile widths). That check is a manual script, **not part of CI**. |

## P1 mini-PC qualification benchmark

The first controlled run used `benchmark_qualification.py` and its 14-case, synthetic, manually labeled dataset against the already-running `qwen-3b.gguf` inference server on 2026-12-25. Reproduce on the mini PC with `python3 benchmark_qualification.py`; run the focused harness tests with `python -m unittest -q test_benchmark_qualification`. The runner prefers the ignored, host-local `qualification_benchmark_cases.json` when present; otherwise it uses the checked-in, sanitized fictional fixture at `data/qualification_benchmark_cases.json`. The host-local run and checked-in fixture use different candidate settings, so their scores are not directly comparable. The benchmark does not invoke Northstar's deterministic screening rules, so these measurements describe raw model extraction/classification, not end-to-end recommendations.

* **Output validity:** 14/14 schema-valid JSON responses.
* **Decision quality:** location 4/14 exact (eligible precision 1/1, recall 1/9); Texas salary region 3/14; salary low/high 6/14 each; target status 6/14; qualification 3/14 (strong precision 3/3, recall 3/11); application history 12/14; travel 11/14.
* **Evidence:** 19/39 required evidence claims had exact source quotes; 14 were missing and 6 were supplied without an exact source match. Of 35 nonempty quotes, 28 matched exactly (20% quote-mismatch rate). This literal citation check is **not** a semantic hallucination-rate measurement.
* **Performance:** mean serial request latency 9.262 s; p95 12.684 s; mean generation throughput 20.39 tokens/s. Linear inference-only estimates are 7.7 minutes for 50 jobs, 15.4 minutes for 100, and 46.3 minutes for 300; discovery and persistence are excluded.
* **Resources and limits:** server RSS after the run was 3,803 MiB and the reported high-water mark was 3,803 MiB; sampled CPU use averaged 198% of one core. Model initialization, true time-to-first-token (the client uses non-streaming responses), and GPU utilization were not measured. One benchmark run is not a stability estimate.
* **Assessment:** do not use this 3B configuration for autonomous qualification without substantial improvement; valid JSON did not translate into reliable eligibility, pay, or qualification decisions. Do not replace the working model based on this run alone. Post-run verification confirmed the user-level `ed-northstar-llm.service` is active/running and the loopback health endpoint returns 200. A system-level `systemctl` query reports inactive because this is a user unit; the model remains systemd-managed.

## Discovery coverage today

| Source | State |
|---|---|
| Amazon, Apple, Snowflake | Direct employer sources |
| Microsoft | Direct; rate-limited by the employer. A per-query isolation and cool-down fix is deployed but **not yet observed on a live run** |
| Greenhouse, Lever, Ashby, Workday, SmartRecruiters | Direct ATS adapters driven by a configurable employer registry. Registry boards are bounded and report partial/error states; newly discovered boards remain unverified until independently confirmed. |
| Remotive | Deferred by its usage guidance; reported as deferred, not as a failure |
| Gmail job alerts | Indirect. LinkedIn and Indeed appear **only** through alert emails and are never presented as complete coverage of either site |
| LinkedIn, Indeed (direct) | No authorized direct search is configured. Indirect alert coverage is separately labeled and its saved-search plan is shown. |
| Google, Meta | Direct search unavailable under current access constraints; any alert email evidence is labeled indirect. |
| iCIMS | Adapter support exists, but no seed tenant has been verified; broad coverage is not claimed. |

The candidate-driven discovery integration is present in the `discovery-redesign` branch. It has not yet been deployed or independently run against the live schedule. Live ATS responses, source authorization and coverage completeness remain variable and are not established by unit tests.

**P0 correctness fixes in this branch:** contradictory remote-location evidence is marked conflicting and cannot produce an unconditional recommendation; eligible/excluded state lists and regional salary bands are parsed deterministically; below-target compensation defaults to MAYBE and can be changed in the candidate profile; carried-forward postings require freshness verification; successful-source checkpoints wait for durable results and report writes. Focused regressions and the full local suite pass. These changes are **not live-verified or deployed**, so do not treat them as operationally validated on the mini PC.

**Deployment clarification, 2026-12-25:** only the narrow Snowflake location-label and explicit state-restriction correction has been deployed from this branch. The broader discovery redesign and remaining P0 changes are still staging-only. Production remains Qwen2.5 3B Q4_K_M, four CPU threads, 4,096 context and the existing 4,500 MiB service cap.

**Additional staging-only employer-evidence corrections:** travel percentages now handle punctuation, ranges, decimals and conflicting no-travel statements; inline "strong plus" qualifications are not treated as mandatory; personal-attributes headings end the required-qualification section; workplace-equity and bonus-skill labels are not compensation. Four manually labeled development-field probes from original Databricks, Egen and Cloudflare postings improved from 0/4 to 4/4. This small, non-independent sample is not a holdout, recommendation-accuracy estimate or architecture score. The private 304-job deployed re-score changed eight coarse location statuses but no recommendations; saved reports and application records were not rewritten.

### Frozen-excerpt qualification follow-up (staging only, 2026-12-25)

`test_job_validation.py` preserves the supplied public posting excerpts for six reported defects. The eight added tests also contain explicitly synthetic/abbreviated guards for optional pre-sales experience, section boundaries, mixed mandatory/preferred clauses, and genuine compensation awards. The original 22 validation tests passed before the additions; the expanded 30-test module then reproduced 17 failed assertions/subtests before the parser correction and passed afterward. The eight reported field probes improved from 0/8 in the captured 12-posting baseline to 8/8 against these excerpts; this is not a new full-posting replay. The full Windows suite passed 682 tests with 13 platform skips.

| Supplied posting excerpt | Required count before / after | Corrected field assertions |
|---|---|---|
| Perplexity, Ashby `5149f625-1c76-4ca1-b076-7b81ed23c758` | 0 / 2 | Uppercase `QUALIFICATIONS` starts the section; both `Bonus:` skill items remain optional and neither is compensation. |
| Dataiku, Greenhouse `6275319004` | 0 / 1 | Curly-apostrophe `What you'll need to be successful` is recognized; the separate "preferred but not required" guard stays optional; internal equity is not stock compensation. |
| Grafana, Greenhouse `6239646004` | 0 / 1 | The complete mixed 5+ years / ideally item is retained; ideal geography remains a preference; `Compensation & Rewards:` ends the section. |
| Supabase, Ashby `282d1dfb-b162-4ce4-a938-c4b2173230e0` | 0 / 1 | Explicit required experience survives the soft heading. Its other unmarked item is not promoted to mandatory; ordinary "plus" is not an optional marker under a formal heading. |
| Cohere, Ashby `55505e1f-eda4-4680-a382-ac4151380ee4` | 0 / 1 | Only explicit English `Must have` is mandatory; Arabic `Preferred` and unmarked AI-tool comfort stay optional. |
| Cloudflare, Greenhouse `7967144` | 0 / 0 | Desirable/bonus sections stay nonmandatory; `Bonus Points` is not compensation; the earlier 20-50% travel-range guard still flags travel over 30%. |

Compensation-component matching keeps financial annual-performance/cash/sign-on bonuses and stock/RSU/ESOP awards, including when earlier skill or pay-equity text is present. Formal headings and explicitly soft/partial headings have separate defaults; negated "not required" wording does not hide a separate mandatory clause. Existing Python-plus-SQL, salary-range, location-conflict and travel tests still pass.

These are deterministic **excerpt-level development regressions**, not another run against all 12 full employer postings, an independent holdout, candidate qualification verification, or evidence of recommendation accuracy. No source endpoint was fetched or retried (the earlier Ashby 403 remains unresolved), no LLM was invoked, and no saved report, application record or private candidate data was used or rewritten. All six excerpt probes still return `needs_review`, unverified annual base pay and only likely location eligibility using the synthetic public-test job wrapper; the strict explicit annual U.S. base-pay and affirmative location gates are unchanged. No mini-PC access, deployment, service/networking change or integration of peer branches occurred. Production validation remains outstanding.

### Ideal-candidate minimums follow-up (staging only, 2026-12-25)

MongoDB Advisory Solutions Architect, Singapore, Greenhouse `8023912`, was evaluated from a supplied full public source-only fixture, with HTML normalization checked against its captured description. The previous parser returned zero required items because `As an ideal candidate, you will have:` was not recognized. This generic heading now uses the existing soft-section rule: only explicit mandatory wording is retained, and `You may also have:` ends the section. The full fixture now retains three source items: the mixed ideal 12+ years / minimum seven years pre-sales clause, minimum three years scripting/programming, and explicit legal right to work in Singapore. The preferred 12+ years is not a new minimum; the mixed item remains verbatim.

One added regression uses only minimal source excerpts, not the entire posting. It failed before the correction and now retains the two experience items, excludes optional certifications and unmarked ideal-context skills, and verifies the optional-section boundary under a formal heading. The full source replay separately confirms certification remains optional, 25% travel remains captured without a high-travel flag, location remains `eligibility_unknown`, annual U.S. base remains `unverified`, compensation components remain empty, and the lane remains `needs_review`. Existing mixed mandatory/preferred clauses and genuine stock awards are unchanged. The targeted module passed 31 tests; the full Windows suite passed 683 tests with 13 skips.

The coordinator separately reports that the previous `7cb2e9c` exact Git LF export passed its 30 targeted Linux tests and the original twelve-posting replay passed 12/12 source-field checks after correcting two invalid evaluation assertions, not after another parser fix. Dataiku's full compensation paragraph genuinely offers stock options later: its Equity evidence must be retained when it quotes those awards rather than internal pay equity. Its mixed pre-sales/environment preference is grammatically ambiguous; the source-field assertion checks explicit cloud-experience capture only. These coordinator-reported results were not independently rerun here and do not establish recommendation accuracy.

MongoDB is now **development data, not a holdout**. This follow-up used no source network requests, LLM calls, private candidate data, mini-PC access, deployment or production changes. The new revision has not been validated on Linux or against the full original twelve-posting replay; only its full MongoDB fixture and the local regression suite were rerun here.

**Staging-only inference deadline correction:** priority yielding, server readiness and generation share one request budget. The authenticated loopback HTTP client interrupts slow headers and trickling response bodies at its absolute deadline and does not follow redirects or use proxies. A connected server's health timeout cannot launch a second model process. Metrics and cache SQLite lock waits use the remaining budget and report failures explicitly; ordinary database callers keep their existing 30-second default. These are bounded regression tests with fake loopback servers and temporary databases, not measured production improvements or hard real-time guarantees for filesystem I/O. That correction passed the complete 674-test Windows suite with 13 skips; it has not been rerun on Linux or deployed.

**Reliability protocol update:** the initial observational window is 48 hours, with an interim report after 24 hours and a final report after 48 hours, preserving the original start time. Controlled failure/recovery tests are separate from passive production observation; monitoring continues afterward. Broader Phase 2 measurements and independently validated architecture scores remain incomplete.

## Safety properties

* Never submits an application. Gmail sending requires fresh per-message approval and the send scope is not yet consented, so nothing has ever been sent.
* Dashboard listens on `127.0.0.1` only, with one-use sign-in links, session management and CSRF protection.
* No credentials, résumés, databases, chat history or model files are in the repository; a history scan found none.
* Screening rules are conservative: $170K minimum base and $190K target are configurable; bonus/equity/OTE do not count as base, a generic "Remote" label does not prove Texas eligibility, conflicting or unknown eligibility is not verified, below-target pay defaults to MAYBE, and a shortlist is not a recommendation.

## Other known limitations

* The résumé engine understands one layout and refuses documents it does not recognise.
* The remaining roughly 7 MB of the dashboard page is full job descriptions and résumé evidence per posting, which is acceptable locally but would need pagination at larger scale.
* The latest employer-evidence and inference-deadline fixes are not deployed during the initial read-only 48-hour reliability observation.
