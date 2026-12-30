# Northstar: status, evidence and known gaps

This page is meant for a reviewer. It states what exists, how it was checked, and what is **not** done. It does not claim a numeric score.

**Accuracy and reliability sprint (fit-2.3).**

* **Mandatory specialized experience (pull request #3).** As submitted, the gate held 87 of 146 provisional APPLY
  results on a read-only rescreen of the saved postings, mostly on broad or "A or B" wording. After parser fixes it holds
  15, mostly named specialties. Blind 122-line holdout, first attempt: 14 missed / 29 false holds as submitted, 17 / 8
  with the fixes; 7 / 1 after fixing the general defects it showed (development figure). See
  [mandatory-experience.md](mandatory-experience.md).
* **Posting details are reused between runs** for about three days, so large boards no longer spend their time budget
  re-downloading them. The effect on coverage is not yet measured.
* **Texas listed on its own in a list of states** is no longer excluded as out of scope.
* **Exact-requisition receipts** (completed application, naming the requisition) now mark a posting applied. Only the
  status is derived; the ledger is not written.
* **The report detail window is configurable** (`retention.json`, default unchanged).
* **Audit of the top 50 provisional APPLY results.** Site-reliability and platform roles (a configured secondary lane),
  onsite Dallas roles (51 of 131 are onsite; onsite is "selective" in the preferences), and a few hardware or systems
  architecture titles rank beside the target work. These are preference choices and were not changed.

**Phase 3 (fit-2.2, validation-2.3).** Each item says what it was checked against. "Holdout" means cases written by a
separate agent that never saw the code; because the rules were then tuned until most cases passed, the final numbers
are development evidence, not an accuracy estimate. "Saved postings" means the ~1,500 postings in the latest saved
report, rescreened in memory with nothing written. Production effect is not claimed here: it is recorded with each
release.

* **Credentials are checked for current validity.** A held-in-the-past clearance or an expired certification no longer
  satisfies a question that asks for an active one; credential evidence must also be relevant to the question and
  within its validity. Holdout of 218 cases: before 127 correct with 65 unsafe, first change 189 with 3 unsafe, final 218
  with 0 unsafe and 0 over-strict (the final figure includes tuning against this holdout). A credential fact with no
  date does not satisfy an explicit "active/valid/current" question: a deliberate policy, and it leaves the question
  unresolved for you. No candidate facts exist in production yet, so this has not run on real data.
* **Hourly pay is annualized only when the engagement is established.** The configured floor applies only to W-2 or
  direct full-time work with no contractor, C2C or part-time option; unestablished pay stays for review and never
  excludes. Holdout of 146 cases: 81 correct before, 107 with 0 unsafe after the first change, 145 final. The one miss
  ("Starting at $90/hour. W-2...") follows the existing open-ended-range policy and was left as it is.
* **Role fit follows the professional function, not overlapping technology** (`role_function.py`, `fit-2.2`). Security
  engineering, software engineering, business analytics, machine-learning engineering and people-management roles no
  longer score as the target architecture, presales and data-engineering work because they share tools; a mismatch
  lowers the family score, discounts mismatched lines and caps the recommendation at MAYBE. SRE, DevOps and cloud-platform
  work is left to selective evaluation as the specification says. Blind holdout of 162 cases: before 146 correct with 6
  unsafe APPLY, final 152 with 0 unsafe and 0 function-related over-strict; the ten misses are the same ones as before
  (three technical scores of 59.6-59.7 against a floor of 60, one coding-heavy lead role, three lane-6 MAYBEs, three
  review cases below 70). Tuned using both the holdout and the saved postings. Saved postings: APPLY-like 192 before,
  147 after. Judgment calls you may disagree with: a machine-learning platform role stays APPLY (it is lane-6 work), a
  security-engineering forward-deployed role and a director-level technical-architect role were demoted, and five
  titles that do not sound like the target (technical account managers, a machine-learning platform engineer, an
  analytics engineer) remain APPLY-like.
* **History review is ordered by fit.** The queue ranks provisional APPLY roles first, then by score band and by how few
  candidate matches need checking, shows up to three saved-email dates and subjects per row, and has a "Priority fit
  only" filter. Unknown history is never cleared automatically. Unit and browser tests only; browser tests do not run in
  CI. Not yet used on production history.
* **Slow Workday boards can no longer starve the rest.** Measured on production before the change: all five scheduled
  runs since the regex fix ended "partial" (16.5-20.4 minutes); of 51 Workday boards 25 were partial and 26 failed (22
  "skipped: time budget", 4 HTTP 429); six slow tenants consumed 2,378 seconds for 65 postings; Greenhouse, Ashby and
  Lever were healthy. Changes: a per-board time cap (Workday 150 seconds), boards read least-recently first so an unread
  board goes first, and a per-family coverage view (boards read in 24 and 72 hours, skipped, failed, starved,
  recoveries, and qualified and recommended counts per family) with starved boards raising an attention reason.
  **Whether coverage actually improves is not validated**: it needs several natural scheduled runs after release.
* **Retention is a proposal, not a change.** [`retention-and-archival.md`](retention-and-archival.md) and the read-only
  `retention_plan.py` measure the database (526 MiB, 24 runs at about 19 MiB, zlib ratio about 16%) and compare
  options. Nothing was deleted; it needs your decision.
* **Master review and discovery recall (tools).** `master_review.py` produces a read-only review packet for the four
  masters (lines with no source in your examples, differences between masters, format conformance, page count, missing
  template). On the production masters: all four are still derived, two headlines appear in none of your examples,
  every master carries the same six credentials (one lists them in a different order), all render at two pages and match
  the derived standard, and the authoritative template is still missing. `discovery_recall.py` measures whether known
  postings were found and why not; the accuracy score is now labelled as recall among retrieved postings only. There is
  no known-postings list yet, so **discovery recall has not been measured**. The saved report holds only ATS and direct
  postings (no Gmail, LinkedIn or Indeed postings and no multi-source overlap), so it cannot estimate recall either.
* **Operations plans** ([`operations-plans.md`](operations-plans.md)) cover encrypted off-machine backups, startup
  without Windows sign-in, failure notifications and private Tailscale access. They are plans with measured starting
  points and acceptance tests; nothing has been installed or changed.
* **Measured on production after release 0856019 (2026-12-29).** The release took a verified backup and proved its
  restore (both databases row-for-row, 156 files byte-for-byte), restarted the dashboard and model service, and passed all
  12 release checks and all three database integrity checks. Rescreening the saved report (1,531 postings from 159
  employers) gave 147 provisional APPLY (192 before; the in-memory prediction was 147), 388 MAYBE, 78 other
  needs-verification and 918 skipped. **No posting is yet an actionable recommendation**: every one is still blocked by
  unconfirmed history (1,522 unknown, 9 possible); 67 provisional APPLY are blocked by history alone, and the review
  queue holds 186 entries (99 APPLY, 87 MAYBE) and renders 60 rows in 0.12 seconds. By title, 119 of the 147 provisional
  APPLY have a core target-function title, 15 are SRE, platform or AI-engineering roles (search lane 6, evaluated
  selectively by design) and 13 name another function or specialty (for example consulting in a practice area the
  résumés do not show, or FinOps and HPC work). That is a title-heuristic count, not an accuracy measurement; the blind
  labels are what will measure precision. The next rule iteration should require positive target-function evidence for a
  title that names no target or lane-6 function, validated on a new blind holdout rather than tuned on these titles.
  Whether the Workday per-board cap and least-recently-read ordering raise coverage is still unmeasured: it needs
  several natural scheduled runs.
* **A display defect in the new coverage view was found by checking it against production, and fixed (94aff92).** The
  per-family view called a board "chronic" whenever its stored consecutive-failure counter was high. That counter resets
  only on a full success, so Workday boards that now return partial data still carried counts from the 12-28 failures and
  41 of 51 boards showed as chronic. A board is now chronic only when its latest outcome is failed or skipped, which gives
  25 (22 skipped and 4 failed boards were measured; 25 of those 26 have reached the threshold). This changes only the
  Operations panel; screening results are identical (125 shortlisted, 1,194 needing verification, 212 screened out).
  It was released the same day with a verified backup and restore proof, 51 release checks and all integrity checks.

Still needs you: history confirmations; the 120 blind labels at `/label`; a known-postings list; the master approvals,
the authoritative template and your consulting details; the retention option; and approval for each plan above.

**Phase 2 continued (validation-2.2).**

* History: a review queue separates confirmed applied, confirmed not applied, possible matches and unknown; bulk
  confirmation and reviewed saved evidence; a message naming the exact requisition can never be set aside. Unknown is
  never read as not applied.
* Compensation: one policy for screening, recommendations and preparation; only a verified base ceiling below the floor
  excludes, crossing ranges and undisclosed pay require acknowledgement, and bonus-inclusive ranges are not base pay.
* Answer integrity: a verified fact supports a question only when it is relevant to it (`answer_evidence.py`).
* Screening: state allow-lists now override a generic "U.S. remote" label; required languages and held clearances the
  résumés do not show keep a posting out of APPLY.
* Operations: run history, source health and coverage panel; alerts when the latest run failed or a slot was missed;
  Workday boards read least-recently first; job-alert companies checked first for public boards.
* Résumés: the most relevant lines lead each section, within the same two-page and copy-only checks.
* Dashboard: no axe violations on desktop or phone sizes (they were serious `nested-interactive` and `target-size`
  findings on every card), gzip for the main page, offscreen cards not rendered until needed.
* Second opinion (manual hand-off, off by default). A development comparison on 32 questions about 16 synthetic
  postings, with expected answers written by the developer before any run (not independent): rules alone 19/32; rules
  plus Codex CLI 28/32; plus Copilot 28/32; plus the local 3B model 17/32. Some validator fixes followed the first run
  (first attempt 26/32 for both managed options and 21/32 for local; the fixes let more wrong local replies through).
  The automatic trigger would have fired on only 1 of 16 synthetic postings but on about half of eligible real ones, so
  it stays on demand.

Not done: independent precision/recall labels (a blind 120-posting sheet waits at `/label`), user-approved masters and
template, phone access on a physical device, start-up without Windows sign-in, off-machine backups, and authorized
LinkedIn/Indeed/Google/Meta search (email alerts are the only path).

**Review fixes and real-posting corrections (2026-12-29).** Two automated code reviews found defects that were reproduced
and fixed: an unlabelled requisition number in an application message now counts as history evidence, a single "not
applied" save can be undone, and the narrowed location exclusions no longer hide an office requirement stated next to a
visit, travel or "remotely" phrase, or a residency rule phrased "if you ..., please ...". Probing the saved real postings
found more than half of 55 "conflicting location" verdicts were false (fair-chance and employer-entity notices, one-time
onboarding, pay cross-references). After the fixes 20 conflicts remain, and the listed ones are real requirements. An
in-memory rescreen of the saved report moved 3 roles wrongly skipped for an onboarding visit into the provisional APPLY
group, excluded 2 whose base ceiling is below the floor and 3 with explicit restrictions, and now treats a bare "Dallas"
or "Plano" headline like "Dallas, TX" (location verified, arrangement unknown, so capped at MAYBE). These are
development checks on the same corpus, not an accuracy measurement.

**Backups were about to fail (2026-12-29).** The search history keeps every run's full report (about 65 MB a run since
discovery grew to ~1,500 postings) and passed 512 MiB, which the backup verifier rejected; the release's own backup
guard stopped the deployment with nothing changed, and that night's scheduled backup would have failed the same way.
Databases are now streamed with a much higher limit. The history still grows about 200 MB a day; a retention policy
needs your decision and is not implemented.

**Commute and unknown-place correction (validation-1.12 / fit-1.12, staging only).** Explicit mandatory proximity,
commute, drive-time or distance conditions now require geographic review rather than assuming a candidate's commute or
rejecting an unmeasured distance. Unrecognized places in explicit residency requirements and exclusion-from-consideration
wording also require review. The evidence includes the posting statement. Optional proximity, conditional requirements
and occasional work travel are not themselves a mandatory commute. Explicit residency, relocation and home-address
requirements do not depend on place-name capitalization. An ambiguous "work in X" requires independent geographic
evidence rather than treating a capitalized technology or discipline as a place; "work remotely from home" does not
add an unknown-place restriction. Saved validation and fit versions are invalidated;
application preparation and approval independently re-screen geographic evidence. These are deterministic textual
rules, not geocoding or proof of candidate eligibility: unfamiliar wording, conditional scope and ambiguous places can
still require human review. The synthetic holdout is development evidence, not a population accuracy estimate. Nothing
in this entry asserts deployment, production screening or autonomous submission.

**Historical development validation: geographic-restriction correction (validation-1.11 / fit-1.11, staging only).** An
independent review showed that explicit role restrictions in the description ("only available to residents of Florida",
"unable to hire candidates in Texas", "a remote role based in Germany", "Remote within Germany only") still produced an
APPLY recommendation under a Texas-remote headline. `job_validation.location_check` now reads geographic restrictions
with one structural analyzer instead of fixed phrase tables: place mentions (states and abbreviations, U.S. regions and
cities, countries, regions, major foreign cities and demonyms before a person noun) are grouped and judged by whether a
cue that is bound to the role or candidate governs them (residency, "only", hiring refusal, based-in, work
authorization, payroll or entity limits, on-site or relocation duty). Customers, partners, products, benefits,
offices, headquarters, travel, pay-zone and salary-scope notes, soft "ideally" preferences and negated statements ("you do
not need to be based in Ireland") are not restrictions. One shared subject rule decides whether a clause is about the
role or about someone or something else, for the new analyzer, the unresolved fallback and the legacy state regexes
alike: a customer, partner, subsidiary, product or other party or thing scopes the clause out only when it is the head of
the subject noun phrase ("our customers", "members of our loyalty programme"), or is the subject of the clause itself
while a person appears only in a "for/of ..." complement ("benefits may vary for employees based outside the U.S."), so a
modifier ("partner engineers", "our account managers", "software engineers") no longer hides the person who would hold
the role. Person and agent nouns
are recognized by form, so unusual occupations are not enumerated, but a party noun that is not on the party list, or an
occupation that does not end in an agent suffix, can still be misjudged. Findings are negative evidence only and never verify eligibility. A
restriction that leaves the candidate's home state out is a conflict (NEEDS VERIFICATION, with the restriction text kept)
when the headline already claims Texas, a regional headline that may contain Texas, or a U.S.-remote headline; without
such a headline it is a hard exclusion. A stated allowed list that names the home state, or the whole United States, no
longer lets the legacy "must live in" check downgrade a Texas-remote headline. A clearly role-bound residency or
work-location requirement whose place cannot be parsed ("must reside in <unknown province>") is reported as unresolved
instead of silently keeping verified eligibility; that fallback and the legacy "must live in" check both honor subject
scope (customers, subsidiaries, products) and negation. Headline-only foreign locations are unchanged.

Saved results cannot carry a stale decision across this change. `screen()` now emits `rules_version` and a
`posting_digest` of the posting evidence it was computed from; `job_fit` reuses a saved validation only with the current
`rules_version`, the same profile and an unchanged posting digest (otherwise it recomputes the deterministic screening),
and `application_agent.eligibility` (used by prepare, approve, draft blockers, question discovery and dispatch) requires the current screening rules and fit engine and also recomputes
the location, pay, lane and clearance gates from the posting's own text, so a cached positive validation or fit cannot
authorize a posting whose text was edited or that was screened under older rules; an invalid candidate profile is
returned as an explicit blocker rather than raising. The canonical refresh path for saved
results remains `job_product.py --rescreen-saved`, which always recomputes validation; nothing was rescreened or deployed
during this development.

Evidence, development only: the seven reported statements went from 7/7 APPLY to 7/7 NEEDS VERIFICATION under a
Texas-remote headline and to a hard exclusion without one. Independent authors without repository access wrote five
fictional holdout sets (about 40% restricting, 60% benign, including customer, travel, office, product, pay-zone and
compatible-restriction snippets). Recall on the first run of each set before any rule was tuned to it was 37/50, 33/50,
23/50, 34/50 and 33/50, with 0 false flags in 0/80, 0/70, 0/70, 0/70 and 1/70 benign items (the one false flag was a
regional pay note and was fixed). After tuning to those misses the same sets give 49/50, 50/50, 46/50, 48/50 and 40/50 with
0 false flags in 450 benign items, but those are regression numbers, not unseen-data accuracy. The observed first-run
recall of 46-74% is uncalibrated evidence from fictional, synthetic sets, not an estimate for real postings. An offline replay of the 310 postings saved by the deployed run (no network,
no production write) changed 28 postings and none of the 121 verified ones: 20 Cloudflare "Available Location(s)"
postings became hard exclusions, and Grafana ("Located on the West Coast"), Collibra (on-site in Chantilly, Virginia),
three OpenAI ("based in our SF or NYC office"), two Snowflake and one Databricks posting became conflicts to verify. Each
was read and judged a real restriction. Remaining limits: indirect or anaphoric statements ("those states", the country
of a registered entity), implied on-site duty without a place anchor, FAQ answers, licensure-driven limits, unlisted
cities, provinces and demonyms, and time-zone or "Sun Belt" style regions are not detected. An unlisted place is also missed
when no cue is bound to the role ("We require you to live in <unlisted canton>", "Candidates residing outside <unlisted
territory> will not be considered"); detection is keyword and
grammar based and has no semantic understanding. The remaining restriction misses are kept in
`test_geographic_restrictions.py` as documented limitations.

**Historical development validation: qualification-section boundary follow-up (fit-1.6).** Compensation-and-benefits and
explicit recruitment-fraud/company-footer headings now end a qualification section. A later explicit
qualification heading can start another section, preserving mandatory legal or security requirements
and optional skills. The parser does not claim to recognize every possible employer footer.

On the retained Dataiku posting saved by the deployed fit-1.5 run, required scoring lines changed
from 22 to 9, removing 13 compensation and recruiting-footer lines; its local replay total changed
from 76 to 79, while the provisional MAYBE and location/history blockers stayed unchanged. The
other eight saved postings retained their extracted lines, scores and blockers. A separate replay of
the retained Dataiku response could not recognize its encoded curly-apostrophe heading in either
version, so it is not evidence that the footer correction works for that differently decoded input.
These are development comparisons with an unverified corpus, not verified candidate qualifications
or an accuracy estimate. During those development checks, no employer fetch, LLM request,
production rescreen or deployment was performed.

**Historical development validation: clearance-prerequisite correction (fit-1.7).** An explicit, unconditional clearance
statement is now recorded in `requirements.clearance_prerequisites` wherever it appears in the
posting, including before any qualification heading (for example "this role requires the eligibility
to obtain an active Public Trust, Secret or Top Secret clearance"). Each entry keeps the source
wording and a kind: `eligibility` (eligible or able to obtain one), `held` (an active or current
clearance) or `unspecified`; eligibility to obtain is not treated as already holding a clearance. The
statement is shown in the screening "Work authorization / clearance" hint and open checks, becomes a
`clearance_unresolved` fit blocker, and keeps the posting out of the evidence shortlist. Because that
blocker does not depend on application history, resolving history alone leaves the posting NEEDS
VERIFICATION. Scores, categories, thresholds, the extracted required lines, geography, pay, travel and
history rules are unchanged. Optional ("a plus", "preferred"), negated ("not required", "no clearance
required"), conditional ("may be required", "if required", "ability to obtain ... may be required"),
customer-directed ("customers require clearance") and experience wording ("experience supporting
customers with clearance requirements", "experience obtaining and maintaining clearances") and
general public-sector wording are not promoted. Each clearance mention is judged on its own: a
negation or condition only cancels the mention it governs, and the mandatory wording and the kind
(held or eligibility) are read only from the part of the sentence that mention belongs to. That part
ends at a contrast ("but", "though", ", ideally") or at the and/or/comma between two clearance
mentions, so "must hold a Secret clearance, but eligibility to obtain a TS clearance is not required"
records a held Secret clearance, "eligibility to obtain a Secret clearance is preferred, but an active
TS clearance is required" records a held TS clearance, and "Secret clearance preferred, but five years
of experience is required" records nothing. No citizenship, eligibility or qualification is inferred.
Northstar has no attested clearance field, so the open check is not cleared automatically.
Detection is keyword-based: a bare required-section line is recognized only when the clearance is
named at its start and it is not experience wording, and a source line merged with the preceding
unpunctuated bullet can carry that bullet in its excerpt. Mandatory wording that shares a sentence
with a clearance mention and is not separated from it by any of those breaks is still read as
governing it.

An offline same-source, same-corpus replay of the 310 postings saved by the deployed fit-1.5 run
compared the approved fit-1.6 files with this correction. Eight postings gained a prerequisite (six
eligibility, one held, one unspecified), including the targeted Databricks 8657488002 posting and one
Collibra posting with an explicitly held Top Secret clearance and no extracted requirement lines.
No score, category score, recommendation, provisional class, evidence lane, required line, priority
flag, exclusion, geography, pay or history changed, and every changed posting added only the
`clearance_unresolved` blocker. Eight other clearance clauses were deliberately not promoted; all were
preferred, encouraged or preference wording. Tightening the wording rules after review (conditional,
negated, experience and contrast phrasings) left this replay byte-identical. This is not an accuracy estimate,
candidate-fit validation or a production run: no employer fetch, LLM request, production rescreen or
deployment was performed during those development checks.

Reference deployment: a GMKtec M6 Ultra mini PC, Ubuntu on WSL, CPU-only inference. Everything below that mentions "live" ran there.

## Evidence you can reproduce

```sh
pip install -r requirements-gmail.txt
python -m unittest discover -v
```

* **Final integrated revision.** The complete suite passes on Linux (the mini PC, Python 3.14.4, run from a fresh export as the normal user in a loopback-only network namespace, so nothing could reach the production dashboard or inference server; production files, services, listeners and the model were unchanged before and after) and on Windows with Python 3.14 and with Python 3.12. The Linux run executes the POSIX-only tests that Windows skips. Python 3.12 on Linux was not rerun for this revision because the mini PC has no 3.12 interpreter; earlier revisions passed there in a clean virtual environment with only `requirements-gmail.txt`. Test counts change with every revision, so none are quoted here. None of this was deployed or run against the live production services.
* **Backup coverage (fixed).** The backup tool silently skipped `data/` (the employer seed registry) and `pwa_assets/` (the home-screen icons) because it only knew top-level files, so a restored installation would have lost them. A restore drill against a copy of the runtime files backed up 0 of the 7 `data/` and `pwa_assets/` files before the fix and 7 of 7, byte-identical, after it; `test_backup_northstar.py` pins this. The drill used scratch directories only. Production backups were not changed or restored.
* **Application approval review gate.** Approving a draft now needs the user to see and acknowledge a digest-bound "Review before approval" list (the résumé headline, unverified claims and free-text answers they attested). Posting-derived titles such as Director, team sizes and "led a team" are review items only: they need the acknowledgement but never block. Only a specific people-management claim (for example "managed a team of 20 engineers" or "had 5 direct reports") set against an explicit verified negative (no direct reports, individual contributor, non-managerial) blocks approval, hand-off and dispatch, and that block cannot be acknowledged away. Unknown, unverified or mixed scope is not treated as an explicit negative, so a management claim then becomes a flagged review item rather than a block. The check is keyword-based and says so; it does not understand meaning. Five tests in `test_application_result_integration.py` approved with a bare selection and had to be updated to acknowledge the review: without that they would have kept passing the cases that expect rejection for stale, inactive or rediscovered results, for the wrong reason (a missing acknowledgement). Nothing was submitted to a real employer.
* **Airflow evidence correction (fit-1.4, staging only).** Generic "orchestration" and "workflow orchestration" no longer identify the Apache Airflow product in either a posting or the candidate corpus. Explicit Airflow names still match, and related data-pipeline evidence remains discounted rather than direct. Fictional regressions reproduce the prior false product identification and the false verified-corpus claim for an explicit Airflow requirement. No scoring threshold, application-history gate or requirement cutoff changed. A source-fixed six-posting, one-employer development probe moved one total from 78 to 77; all six remained history-blocked with provisional MAYBE. An uncited domain requirement's partial semantic similarity is not verified experience; zeroing it as a diagnostic bound did not change that case's rounded total or recommendation and was not adopted as a scoring rule. Neither probe measures candidate-fit accuracy, and neither establishes that missing evidence means missing experience.
* **Location and qualification wording correction (fit-1.5, staging only).** A role-specific "Available locations" heading that lists only Switzerland is treated as a foreign-only posting unless the same posting also makes an explicit United States or home-state location or remote claim, in which case the conflict stays unclear instead of becoming a skip. A nested "preferably ... preferred but not required" line and level-dependent "years of experience required will vary" wording are no longer read as hard requirements, and a reclassified variable-leveling line no longer displaces another preferred item. Fictional regressions cover each case, including preserved unknown/possible application history. No scoring threshold or application-history gate changed, and these cases do not measure candidate-fit accuracy.
* **Browser tests run on Windows only.** `test_mobile_browser`, `test_mobile_integration` and the browser class in `test_history_review` (phone layout, touch targets, PWA behaviour, the history-review panel) launch a real browser through Playwright and need Edge or Chrome. When that is unavailable each class skips as a whole in `setUpClass`, so none of its tests run and the report shows one skip per class instead of the individual tests. They ran on Windows (Python 3.14 with Playwright and Edge). Linux, a clean `requirements-gmail.txt` environment and CI skip them, so a green CI run does not cover the phone interface. Installing the PWA on a physical iPhone or Android phone and the Tailscale route are not validated; see [`mobile-access.md`](mobile-access.md).
* **Application-history evidence review (staging only).** The prioritized queue also includes possible-history rows and can read bounded excerpts from existing local candidate and role evidence on demand. Exact requisition links and unambiguous registry aliases surface possible matches only; missing evidence is never treated as proof of non-application. A fresh explicit positive attestation records a confirmed review; negative attestations still fail if any possible match exists. Screening also reapplies alias matches and does not honor a prior negative if the alias registry is incomplete. Evidence can be incomplete, ambiguous or stale; no Gmail scan, production write or live reconciliation was performed by this change.
* **Dropped connection on a rejected request (fixed).** The dashboard answers 401, 403, 413 and 415 before it reads the request body. Closing the socket with unread input makes the operating system reset the connection, and on Windows that discards the response the client has not read yet. A raw client that delayed its body by 2 ms lost the response on 124 of 160 attempts, and the real result-API test failed 5 of 150 runs. The dashboard now drains a declared body briefly (at most 3 seconds and 10 MiB) before closing; afterwards 160 of 160 attempts and 150 of 150 runs passed. `test_dashboard_rejections.py` covers it. It was reproduced on Windows only; the new tests also pass on Linux, but whether the old code failed there was not tested, so a passing Linux run is not evidence that the defect is absent.
* **Résumé import on Windows before Python 3.13 (fixed).** `import_resume_docx` called `os.fchmod`, which Windows lacks before Python 3.13, so a résumé upload crashed the request handler and the client saw a dropped connection. It now sets the owner-only mode on the open descriptor where the platform allows that and on the just-created private temporary file otherwise; validation, the unpredictable temporary name, the no-overwrite rule and cleanup are unchanged. On Windows the mode bits do not restrict access; protection there comes from the directory's inherited permissions. Both dashboard test failures seen earlier on Windows with Python 3.12 had this single cause (the second surfaced as a dropped connection because the handler thread died); neither was the rejected-request reset above. `test_resume_import_does_not_require_os_fchmod` removes `os.fchmod` and fails against the old code on every platform. Production runs on Linux and was never affected.
* Skips are tooling- or platform-specific: on Windows they are the Linux file-lock and POSIX-mode tests, which run on Linux; on Linux they are the optional Playwright, Edge and Node.js tests.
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
| P1 Application-history review queue | Implemented, staging-only | `history_review.py`: a collapsed panel ranks saved provisional APPLY or MAYBE postings whose only open check is `history_unverified` and whose history is unknown or possible. It displays bounded local evidence on demand and requires individual attestations to record applied or not applied; it does not resolve possible matches as negative. Rows are **provisional saved evidence, not eligibility**. Server-side ledger, lifecycle, matching and exact-requisition checks still apply. |
| Application preparation/approval agent | Implemented locally; real submission unavailable | `application_agent.py`, `application_agent_ui.py`, `application_review.py`, `greenhouse_questions.py`: assisted default, explicit candidate and approved-master/template evidence gate, immutable résumé/answer snapshots, atomic approvals, duplicate reservation, uncertain-outcome preservation, manual/user-verified receipt recording, policy lockout and emergency stop. Approval also requires acknowledging a digest-bound review of the headline, unverified claims and free-text answers, and a specific management claim against an explicit verified negative blocks approval (keyword-based, not semantic; unknown scope and posting-derived titles are review-only; see the evidence section). **Read-only Greenhouse question discovery** (documented anonymous GET, fixed host, no redirects/proxies/credentials, bounded, source-identity checked, immutable schema digest with approval invalidation) feeds local answer preparation; it was exercised only with synthetic fakes, never against a real employer. Isolated synthetic regressions and real headless dashboard checks passed; **no live form filling, real employer submission (Greenhouse POST needs an employer-issued API key) or independent autonomous validation**. Existing derived masters were not promoted to approved. See [`application-agent.md`](application-agent.md). |
| P1 Analytics | Implemented, little data | `career_analytics.py`. Most panels are sparse until applications and outcomes exist. |
| P1 Feedback loop | Implemented | `feedback_loop.py`: feedback produces *proposed* scoring adjustments that the user approves; career facts are never modified automatically. |
| P2 Interview agent | **Not started** | |
| P2 Career knowledge base | **Not started as specified** | The résumé engine reads a corpus of verbatim bullets from the user's résumés, but there is no searchable accomplishment store with provenance fields. |
| Semantic matching (embeddings) | **Not implemented** | Matching is keyword and evidence based. |
| Observability | Partial | Cycle, source-run and inference-call records live in SQLite and the dashboard. No structured JSON logging or metrics export. |
| Backup and recovery | Implemented | See [`backup-and-recovery.md`](backup-and-recovery.md). A real backup (123 files) was verified, restored to a scratch directory, compared file by file and database by row count, and the full suite then passed from the restored copy. The tool now also captures `data/` and `pwa_assets/` (previously skipped; see the evidence section); the 123-file drill above predates that fix. Backups are on the same machine until copied elsewhere. |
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

**Staging-only history safety correction:** an exact confirmed ledger application or preserved positive review now takes precedence over a contradictory negative review. Screening reads existing lifecycle events using the same applied-state definition as the lifecycle guard, without creating or migrating that database. The review action rejects a new negative if the ledger, preserved review history, or lifecycle event records an application; an unreadable lifecycle database blocks screening and the action rather than implying no application. Review history is retained rather than truncated. Previously confirmed negatives no longer suppress possible application matches. The evidence view can show matches, but possible matches still cannot be cleared as negative; they require independent verification. Unmatched email is not negative evidence; deployment and live verification remain outstanding.

History collection and recent refresh now preserve previously captured supported job keys and distinct matching metadata when the same message is encountered again. This retains possible matches, not proof of an application; incomplete message-body evidence remains marked incomplete. It does not repair previously lost evidence or guarantee Gmail coverage.

The staging Ashby adapter retains a published `Salary` summary as an unspecified salary range rather than inventing a base-pay label. A reviewed Ramp posting included a 75/25 split despite that summary type; an explicit annual U.S. base amount remains necessary for pay verification. Existing saved postings may require a fresh employer recheck to replace an older synthesized label.

**Additional source-field development audit:** six public employer postings were labeled before the initial parser comparison. Of 49 corrected field labels, the initial comparison had 30 represented matches, five disagreements, and 14 fields not represented; after changes it has 43 represented matches and six not represented. The latter include an unresolved Ramp remote-location ambiguity; uncertainty is not evidence of eligibility. An initial Elastic label incorrectly inferred an annual period and was corrected before this comparison. These sources informed development and are no longer holdouts. The field checks are not a recommendation-accuracy measurement.

Two later Databricks postings were labeled before their first comparison. The first is explicitly remote in Texas; the second lists a Dallas office without establishing remote or hybrid terms. Both have unverified annual base pay, and their stated experience, degree-equivalence, travel and optional certification evidence remains distinct. The first comparison also exposed a mixed coding requirement with an optional technology; scoring now separates the optional clause even when a separate assessment sentence follows it. This small, same-employer sample is now development data and cannot establish generalization. Undisclosed pay remains neutral in fit scoring with the configured recommendation ceiling; the legacy research screen still asks for pay verification. These corrections are staging-only, not an integrated or deployed validation.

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

MongoDB is now **development data, not a holdout**. This follow-up used no source network requests, LLM calls, private candidate data, mini-PC access, deployment or production changes. The new revision has not been validated against the full original twelve-posting replay; only its full MongoDB fixture and the local regression suite were rerun here. (The integrated tree's complete unit suite, including these tests, later passed on Linux; see the evidence section above.)

### Scoring/validation evidence alignment (staging only, 2026-12-25)

The coordinator reports that the previous `6ab79f59` Git LF exports passed 31 Linux validation tests, the revised original source checks (12/12), and MongoDB development checks (5/5), with production hashes and PIDs unchanged. These prior-revision results were not independently rerun here. A subsequent source-line probe reproduced a tightly coupled scoring defect: both deployed `fit-1.0` and staged `fit-1.1` labeled Egen's classic-ML "strong plus" item and Perplexity's `Bonus: background` item `required`, although `job_validation.py` correctly omitted them. The scoring extraction and line-weight/cap definitions were identical across those prior versions for the reported mismatch.

`fit-1.2` now reuses `job_validation.qualification_heading_kind` and `qualification_is_required`, extracted without changing the validator's mandatory/negated/optional clause logic. Both optional source items are `preferred` in scoring, so they use existing preferred weights and cannot produce required-only unmatched-requirement gaps. Unverified skill gaps can still be shown; optional skill evidence is not a candidate fact. Explicit must/minimum clauses in soft sections and independent mandatory clauses in mixed required/preferred sentences remain required, with the mixed source wording preserved verbatim. Desired/desirable and bonus sections remain nonmandatory, optional certification remains preferred, and compensation/benefit headings retain their ignore precedence.

The existing line weights, skill weights and per-kind caps are unchanged; caps now count the classified kind rather than the enclosing section, so optional items cannot consume the required-item allowance. Scoring formulas, profile thresholds, compensation/location/travel gates and seniority logic are unchanged. In particular, MongoDB's ideal 12+ years / actual minimum-seven statement is retained factually, while seniority still records requested years only as assumptions requiring comparison with the candidate's own tenure, not verified numeric eligibility.

Four added scoring regressions reproduced eight failing assertions/subtests before correction, covering the two optional sources, mixed/negated clauses, soft headings and per-kind caps. They now pass, including the technical required-only gap path and existing compensation ignore behavior. The targeted validation/scoring modules passed 104 tests (31 validation, 73 scoring); the complete Windows suite passed 687 tests with 13 skips. A local full MongoDB fixture replay still retains all three explicit requirements in both extractors, excludes optional certifications, captures 25% travel below the flag threshold, and leaves annual U.S. base pay unverified and location eligibility unknown.

This is a deterministic **development-data correction**, not a holdout, candidate qualification determination, recommendation-accuracy estimate or production rescore. The latest scoring revision has not been run against the full original twelve-posting replay (its unit tests later passed in the complete Linux suite of the integrated tree). Existing fit scores/reports were not rewritten, no source endpoint or LLM was called, and no private candidate data, mini-PC access, production changes or deployment were used.

**Staging-only inference deadline correction:** priority yielding, server readiness and generation share one request budget. The authenticated loopback HTTP client interrupts slow headers and trickling response bodies at its absolute deadline and does not follow redirects or use proxies. A connected server's health timeout cannot launch a second model process. Metrics and cache SQLite lock waits use the remaining budget and report failures explicitly; ordinary database callers keep their existing 30-second default. These are bounded regression tests with fake loopback servers and temporary databases, not measured production improvements or hard real-time guarantees for filesystem I/O. That correction passed the complete 674-test Windows suite with 13 skips when it was made; it is included in the integrated tree whose complete suite later passed on Linux (see the evidence section above), and it has not been deployed.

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
