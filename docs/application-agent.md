# Application preparation and approval

The **Application review** view is a local preparation and review queue, not a live employer
form-filling service. Assisted mode is the default. Manual preparation is also available.
**No real submission transport is installed and autonomous submission is disabled.**
Discovery adapters do not imply application API authorization. The one network read is the
documented, anonymous, read-only Greenhouse question-schema lookup described below; it does not
fill, authenticate to or submit anything.

| Capability | Status |
|---|---|
| Local verified-answer preparation, approvals, manual (user-verified) receipts | Available |
| Résumé and answer review: the posting-derived headline, unverified claims and free-text answers are presented and must be acknowledged for the exact snapshot; a specific people-management or direct-report claim contradicting an explicit verified no-direct-reports fact blocks approval (titles, team sizes and unknown/unverified scope are review-only) | Available (keyword check only; it does not prove any statement true) |
| Assisted hand-off: the exact approved answers, exact résumé and the employer's own apply link, which **you** complete and submit | Available (nothing is transmitted by Northstar) |
| Read-only Greenhouse application-question discovery for eligible saved postings | Available (synthetic fakes only in tests; never exercised against a real employer here) |
| Live form filling on an employer site | **Unavailable** |
| Application submission by Northstar (Greenhouse, Lever, Ashby and SmartRecruiters document submission APIs only for employer- or vendor-issued credentials Northstar does not hold; every other employer is unsupported) | **Unavailable** |
| Autonomous submission | **Locked** |

## Prepare and review

1. Import the authoritative approved GovCIO formatting template and the appropriate master in
   Résumé studio. Explicitly review and approve both documents in Application review.
   File presence, an `AVAILABLE` label and a derived-master manifest are **not** approval.
   The original authoritative template was unavailable in prior validation; those derived
   masters remain unapproved until the user supplies and reviews the required documents.
2. Review the complete career-source résumé corpus and explicitly verify candidate fields.
   Each field requires a value and its verification evidence; name and email are required.
   Scoring preferences and declared skills are not verified employment history.
3. Check the employer posting and complete application history, then record the evidence.
   This does not invent missing employer evidence or override the active screening policy.
   Closed/unverified postings, unresolved geography, a published base that cannot reach your floor,
   qualification blockers, conflicting information and previous applications remain blocked.
   One compensation policy applies to screening, recommendations and preparation: only a verified
   annual base ceiling below the floor excludes a posting. A range that crosses the floor, a contract
   rate or an undisclosed salary stays eligible, is labelled "Verify attainable pay" and must be
   acknowledged before approval. OTE, bonus, equity and total compensation never count as base pay.
   Autonomous submission (not enabled) would still require the bottom of the range to meet your minimum.
   Your per-posting attestation can lift only an *unknown* application history. A confirmed
   application, or a `possible` status (matching application email or role evidence found by the
   saved-report screening), is never lifted by it: resolve that evidence in the application history
   first. An attestation is also bound to the exact job evidence, so a later change in the saved
   history status invalidates it.
4. Identify the application questions. For an eligible, verified saved Greenhouse posting,
   **fetch the official question schema** (read-only; see below), review every question and
   prepare from that reviewed set. Otherwise enter the complete question inventory from the
   employer form manually and attest to its completeness. Required questions are identified
   explicitly; ordinary supported fields are populated only from verified candidate facts.
   Unknown or unsupported questions remain unresolved. Sensitive, legal, consent, demographic and
   hidden location questions are never automatically answered. Sensitive disclosures require explicit review
   of their exact answer and evidence (an optional question may be explicitly declined with a reviewed
   `{"declined": true, ...}` answer; required ones cannot). **Legal attestations remain unresolved and block
   approval, hand-off and dispatch even when reviewed or declined.** A prior approval does not override this gate.
   The gate covers questions classified as legal and detected legal-attestation wording in answers; these are
   keyword checks, not a guarantee of detecting every attestation.
5. Prepare a tailored résumé. The existing résumé engine is used without changing its factual,
   formatting or two-page validation. It copies source text rather than generating career
   claims; within each section the lines most relevant to the posting come first, and the original
   order is restored if the reorder would push the document past two pages. Failed or unvalidated
   rendering cannot produce a submission-ready draft.
6. Review the immutable Word snapshot, comparison, candidate/template versions, job evidence
   and answers. Edit answers with factual evidence and explicit review. To revise the résumé,
   edit/import the master, verify its source evidence, approve the new bytes and prepare again.
   Changing a generated file does not change the stored snapshot and invalidates submission
   eligibility. Individual and bulk approvals identify the exact reviewed digest and, when the snapshot has
   review items, the digest of the résumé and answer review you acknowledged (next section).

Bulk approval is atomic: one stale or blocked selection rejects the entire batch. Approving
an application never submits it or marks it Applied. Relevant candidate, template, profile,
job, answer or résumé changes prevent use of old approvals. Editing an answer creates a
new immutable revision and returns the draft to review.

## Résumé and answer review

The résumé engine copies text only from your own supplied résumés, so it cannot write new claims.
A tailored headline only names a vendor platform (Databricks, Snowflake, AWS, Azure, Fabric, Google Cloud)
if the job title names it or it is the employer's own; for an employer that sells none of these, the posting
may also ask for it. Other taglines are dropped, leaving the title alone if none remain.
Copying is not the same as being consistent with your verified facts, and the headline takes its
*title* from the posting. `application_review.py` therefore derives a review from the exact snapshot
(so any edit changes its digest) covering the headline, the tailorable résumé slots and your answers:

| Item | What it means | Effect |
|---|---|---|
| `contradiction` | A **specific, non-negated** people-management claim in the headline, a résumé slot or a free-text answer: "had/with/managed 5 direct reports" or "20 direct reports", or a managerial verb plus a people object ("managed a team", "managed 20 engineers", "supervised staff"), **while a verified `management_scope` or `direct_reports` fact explicitly says there are none** ("no direct reports", "individual contributor", "non-managerial", count 0/none/zero). Negation is local to the three words before the claim, so "I have no direct reports but managed 20 engineers" is still blocked, while "I have no direct reports" and "never managed a team" are not claims. | **Blocks** approval, hand-off and dispatch. Acknowledging cannot clear it: correct the verified facts (the draft becomes stale) or the content, then prepare again. |
| `headline` | The headline's job title comes from the employer's posting and differs from the master headline. | Shown (with the master headline); needs acknowledgement. A target title such as "Director of Engineering" is not evidence you ever had direct reports and is never a contradiction by itself. |
| `unverified_claim` | Changed résumé wording that no verified fact mentions: a **title** (manager, director, VP), a **team size** ("a 20-engineer team", "team of 20", which an individual contributor can support), "led a team", a credential, or a specific management claim while the verified scope is unknown or absent. | Shown with a scope-aware explanation; needs acknowledgement. Review-only, never a proven contradiction. |
| `unverified_qualification` | A detected qualification question or free-text qualification answer does not exactly match a verified candidate qualification fact. This includes option selections as well as free text. | **Blocks** approval, hand-off and dispatch. Verify the exact answer with its candidate source and prepare a fresh snapshot; the employer posting and the answer's own evidence or review are not candidate facts. |
| `unverified_candidate_answer` | Any other factual or unrecognized answer lacks a matching verified candidate fact. | **Blocks** approval, hand-off and dispatch. Generic answer review or employer text cannot establish candidate provenance. |
| `user_attested_answer` | Every free-text answer not backed by a verified field, with matched claim keywords highlighted. | Shown; needs acknowledgement. It is not automatically verified or attributed to the candidate. |

What the verified facts establish about direct reports is reported as `review.verified_scope`
`{state, basis}` (additive; `application_review.VERSION` is 5):

| `state` | Meaning | Hard-block eligible |
|---|---|---|
| `explicit_none` | A verified explicit negative: `management_scope` says no direct reports / individual contributor / non-managerial / never managed, or `direct_reports` is 0, none, zero or no. | Yes, for a specific claim above |
| `not_established` | A scope fact exists but is not an explicit negative: unknown, unverified, "no verified information about direct reports", "none verified", n/a, to be confirmed, mixed ("previously managed 3 engineers", "no longer an individual contributor") or a positive statement. **Not verified is not the same as none.** | No: the claim is presented for acknowledgement |
| `absent` | No scope fact at all. | No: the claim is presented for acknowledgement |

Approval needs `{id, digest, review}` whenever `review.requires_acknowledgement` is true, where
`review` is the displayed `review.digest` for that same snapshot. A missing acknowledgement, a stale one
(for example from before an edit) or an unknown key rejects the whole batch. The `user_approved` audit
entry records `review: {version, digest, acknowledged, items: [{id, kind, where}]}`. A snapshot with
nothing to review (for instance a headline equal to the master's) keeps the bare `{id, digest}` form.

The answer gate requires every factual or unrecognized answer or selected option to match the complete value of a
verified candidate fact, case-insensitively, **and** that fact must be about what the question asks
(`answer_evidence.py`). The question's kind (work authorization, clearance, certification, license, degree, notice,
salary, people management, employment, years, experience, preference) limits which facts count; named technologies,
vendors, credentials, employers and fields must appear in the fact; asked degree, clearance and certification levels
must be reached. So an Azure certification no longer answers an AWS certification or security clearance question, and
sponsorship and authorization facts do not answer each other. Short ambiguous values such as `Yes`, `No` and counts
require an explicit question-to-fact mapping. Only a narrow set of recognized motivation/preference
question-and-answer pairs is exempt; other subjective wording may be blocked. Verify the exact value and source in
**Verified candidate information**, then prepare again; a changed fact invalidates existing snapshots. Exact and
keyword matching may block true paraphrases, and neither matching nor user verification proves truth. Declined
optional answers are exempt from this fact gate. Sensitive questions still require explicit user review; legal
attestations remain blocked regardless.

This is a keyword check, not semantic verification, and the panel says so. It does not prove a statement
true or false, does not read protected résumé text (name, employers, titles, dates, education, which the
explicit master/template approval covers), recognises only the `management_scope` and `direct_reports`
fact names for direct-report contradictions, and does not detect contradictions with other verified facts. "Managed a team" can describe
project coordination and a team size can describe collaboration, so the hard block is deliberately narrow
(a specific claim against an explicit negative) and weaker résumé wording, including a posting-derived title,
a team size and "led a team", is only presented for acknowledgement. Wording the patterns do not recognise
is neither blocked nor flagged. When your verified facts are silent, unknown or ambiguous on scope, a
specific people-management claim is presented for acknowledgement instead of blocked. If a block is wrong
(for example project management wording), correct the verified fact or reword the content; there is no
override.

## Read-only Greenhouse question discovery

`greenhouse_questions.py` reads only the documented anonymous endpoint
`GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs/{job_id}?questions=true`
([Job Board API](https://docs.greenhouse.io/job-board.html)). The separate application POST requires
an employer-issued Job Board API key; it is **not implemented and never attempted**.

* **Identity from saved records only.** The board token and numeric posting id are derived from a
  saved, eligible, active/current result: a Greenhouse-hosted URL (`boards.greenhouse.io`,
  `job-boards.greenhouse.io`) or a custom careers URL with a single `gh_jid` plus the record's own
  `Greenhouse: <board>` source. Conflicting boards, missing or ambiguous ids and non-Greenhouse
  postings are refused as `unsupported_source`. No request field can carry a URL, board or id.
* **Fixed, isolated transport.** One HTTPS request to the fixed host and path, TLS certificate and host
  verification, no redirects, no proxies, no cookies, no authentication or credentials, and a 512 KiB
  body limit. A single attempt: no retry. No candidate, résumé or answer data is part of the request.
* **One absolute time budget.** The 20-second `DEADLINE_SECONDS` covers the whole request (connect, TLS
  handshake, response headers and body), with a 10-second cap on any single wait. Every blocking wait is
  sized to what is left of the budget, the body is read with `read1` so one slow chunk cannot hide behind a
  size-based read, and a watchdog thread shuts the request's sockets down when the budget ends so a
  stalled or slowly trickling connect, handshake, header or body cannot outlive it. An end of stream seen
  after the budget is a `timeout`, never a short body; a body shorter than its declared `Content-Length`
  or a truncated chunked body is `fetch_failed`. The watchdog is cancelled and joined when the request
  ends, and if it cannot start the request fails closed (`fetch_failed`) without being sent.
  **Limits, not hard real-time guarantees:** DNS resolution (`getaddrinfo`) cannot be interrupted, so a
  hung resolver can delay the budget check until it returns; the operating system decides when a woken
  thread runs, so the budget can be overrun by scheduling latency; and an injected test opener is
  bounded by idle timeouts until its response socket is known (only the production opener binds every
  socket, including the handshake and headers, to the budget). Native loopback tests with scaled
  budgets cover trickling bodies, delayed headers, a body that pauses near the deadline, truncated
  streams and a stalled TLS handshake; they are not a claim about real network conditions.
* **Explicit errors.** HTTP failures (including 404 and redirects), timeouts, interrupted or truncated
  transfers, oversize or non-JSON
  responses, schema problems and identity mismatches (different posting id, title, requisition or
  posting link) raise a stable error code and are audited as `questions_source_failed`; they are never an empty
  question list and never store a question set.
* **Normalization.** `questions`, `location_questions`, `compliance` (flat or with nested
  `questions`), `demographic_questions` and `data_compliance` become one local question per source field,
  keeping the source group, field name and type, option labels/values and required status. Hidden
  coordinates, compliance (EEOC) and demographic questions are `sensitive`; each GDPR consent flag is a
  `legal` consent question. Unsupported field types, file uploads other than the résumé, selects with
  no or ambiguous options and unrecognised consent entries are flagged `unsupported` and stay
  unresolved until you answer or explicitly decline them. Free-form demographic options are
  recorded but cannot be selected locally. Employer notices (EEOC and demographic descriptions, the
  GDPR retention period, `demographic_data_consent_applies`, any unrecognised consent keys) are kept as
  plain text in `source` so they are part of the schema digest (a reworded notice invalidates approval)
  and are shown to you under "Employer notice" before you attest. An `include_ai_disclaimer`/
  `ai_disclaimer`/`ai_opt_out_request_url` disclosure is stored with the fetch provenance and shown on
  the source card; Northstar never opts in or out for you.
* **Aggregate fields.** Fields grouped under one source question (for example Resume file and text)
  are alternatives: at least one must be satisfied, not both. The Resume file is satisfied by the
  exact reviewed résumé artifact in the snapshot; any other required group needs a reviewed answer
  to one member.
* **Prefill only from verified facts.** A plain text field is prefilled only when its source field name
  equals the key of a verified candidate fact (for example `email`, `first_name`) and it is not sensitive,
  legal, hidden or unsupported. Nothing is inferred (for example, a full name is not split).
* **Immutable provenance.** Each fetch is stored as append-only evidence
  (`questions_source:<job_key>`) with the source URL, fetch time, response SHA-256, and a canonical
  question-schema digest (volatile fields such as `updated_at` or the description do not change it).
  The source card leads with a short summary (read-only status, posting, local fetch time, field, required
  and needs-review counts); every exact technical value (saved job key, source URL, exact ISO fetch time,
  schema digest, response SHA-256, response size, evidence record and documentation link) sits unchanged
  in a native "Source evidence & audit" disclosure with a touch-sized summary. Employer notices, the AI
  disclosure and every sensitive, legal, hidden, unsupported or unresolved question stay on the card, not
  in that disclosure.
  Prior fetches are never rewritten.
* **Approval binding.** Preparation consumes a stored set by `{id, digest}` (the client cannot supply
  "source" questions), requires it to be the newest fetch for that posting, less than 24 hours old and still
  mapped to the same board/posting. The snapshot records the source and digest, so edits, a changed question
  set, a stale fetch or a changed posting identity block approval and dispatch. `refresh_questions` adopts a
  newly reviewed set as a **new revision** (answers are carried only for byte-for-byte unchanged questions),
  invalidates the approval and preserves earlier revisions, approvals and audit entries.

Discovery adds no transport: `submit` stays unavailable, live form completion stays unavailable and
`capabilities.question_discovery.greenhouse.mode` is `read_only`.

## Authorized methods and the assisted hand-off

`application_methods.py` classifies a saved posting from its own URL/source (Greenhouse, Lever, Ashby,
SmartRecruiters or any other employer site) and reports, per provider, what Northstar may do. It makes no
request, holds no credential and installs no transport. The official documentation for each submission API
describes it for the employer's own site and requires a credential issued to the employer (or, for
SmartRecruiters, to a customer or partner), which a candidate does not hold:

| Provider | Submission by Northstar | Why (official documentation) |
|---|---|---|
| Greenhouse | Unavailable (`employer_credential_required`) | Job Board API application POST uses HTTP Basic auth with the employer's Job Board API key, which must stay on the employer's server ([docs](https://docs.greenhouse.io/job-board.html)) |
| Lever | Unavailable (`employer_credential_required`) | Postings API apply POST needs an API key generated by the employer's Super Admin ([docs](https://github.com/lever/postings-api)) |
| Ashby | Unavailable (`employer_credential_required`) | `applicationForm.submit` requires the `candidatesWrite` permission ([docs](https://developers.ashbyhq.com/reference/applicationformsubmit)) |
| SmartRecruiters | Unavailable (`employer_credential_required`) | The Application API is offered to customers and partners with SmartRecruiters authorization ([docs](https://developers.smartrecruiters.com/docs/application-api)) |
| Any other employer site | Unavailable (`no_authorized_method`) | No authorized programmatic method is implemented |

The matrix is returned as `capabilities.methods`; a draft's own packet carries `method` (the provider,
`submission: {available: false, status, requires, documentation}`, `question_discovery` and
`assisted_handoff`). Nothing reports an unavailable method as available, and a future adapter would still need
an authorized credential, the `Transport` contract below and independent validation.

**Assisted hand-off** (`handoff` action) is the supported route. For an *approved* snapshot it revalidates every
current gate (exact digest and approval, objective eligibility, posting freshness, candidate/template/résumé
state, question source, duplicate and application history, an active/current result, emergency stop off, and a
plain public HTTPS employer link taken only from the saved posting; a request can never carry a URL) and then
returns a deterministic **packet**: the employer link, the exact immutable résumé download and SHA-256, the
reviewed answers in form order with sensitive/legal/hidden/declined/alternative status, the instructions and the
method limits. Every answer is copy-only; nothing is filled in or sent. Multi-select answers are shown as
separate reviewed options with individual copy buttons; select each on the employer's form rather than
pasting a joined string. The packet digest, provider, link and
revision are appended to the audit (`handoff_prepared`), and a refused hand-off is audited as `handoff_paused`.

A hand-off reserves nothing and never marks a job Applied. Because you may submit outside Northstar, the queue
lists hand-offs that have no recorded receipt, and a later hand-off for the same requisition (another draft, or a
newer revision of the same one) warns about them. Editing answers after a hand-off still invalidates the approval
and hides the packet; if you had already submitted the earlier revision, `confirm_manual` accepts the digest of
an **earlier approved revision that was actually handed off** (never one that was not), and the attempt records
that revision's exact résumé and answers. After any receipt, every other draft for the requisition is blocked.
Only a recorded, reviewed employer confirmation advances Applied.

## Submission and historical confirmation

The built-in fallback is to complete the employer's application yourself, respecting its
terms, access restrictions and authentication. Do not bypass CAPTCHA or anti-automation
controls. No browser credential handling, ATS POST endpoint, paid API or remote résumé
upload has been added.

After an actual manual application, record the employer confirmation ID and receipt evidence,
explicitly confirming that the **exact previously approved résumé and answers** were submitted.
The receipt is labeled `manual_user_verified`, not independently validated automation.
This historical action can also reconcile an uncertain dispatch without sending anything
again. A cleared, archived, missing or subsequently closed result does not erase an actual
receipt. It does not restore result visibility, overwrite discovery state or grant permission
for a new application. Other historical applications still use the existing lifecycle panel.

The internal `Transport` contract is an extension point for a future **authorized** adapter,
not a working employer integration. Trusted code must implement:

| Method | Contract |
|---|---|
| `preflight(public_job, questions)` | Retrieve current public employer posting/form evidence without transmitting candidate information. Return public posting fields plus `application_posting` availability, timezone-aware check timestamp and evidence, and the complete question list. Changed posting/form evidence requires new preparation/review. |
| `submit(snapshot, resume_bytes, idempotency_key)` | Use only the approved authorized method, returning a `Receipt` with `confirmed`, `failed` (known rejection) or `unconfirmed` (possible transmission). Respect authentication, platform restrictions and CAPTCHA; do not bypass them. |
| `verify(receipt, snapshot, idempotency_key)` | Independently verify the employer confirmation ID/evidence against the exact requisition and submitted payload. HTTP success or a boolean in a response is not confirmation. |

Local question, eligibility and approval gates run **before** any adapter preflight. Its inputs
exclude candidate facts, career excerpts, fit scores, answers and résumé bytes. The active
screening API rechecks fresh public evidence before dispatch. Posting/history, geography,
compensation and duplicate state are checked independently of fit score. A database uniqueness
reservation is committed before external effects; source aliases use employer/requisition
identity, or a canonical URL preserving requisition query parameters.

Crashes, invalid receipts, network timeouts and unverified confirmations remain `unconfirmed`;
they never advance Applied and are never blindly retried. Repeating a completed dispatch
returns its recorded outcome rather than sending again. A reviewed exact historical receipt
can reconcile `unconfirmed`. Known failed/rejected outcomes require conflict resolution,
not automatic retries. Resume bytes and all answer versions, approvals, attempted snapshots,
confirmation evidence and outcomes remain in the append-only audit/version history.

Confirmed outcomes attach the exact résumé version and append an Applied event in the
existing lifecycle transaction. The lifecycle's existing explicit-consent `actor=user`
convention is retained; the agent audit separately records manual/adapter origin and actual
operating mode. Result visibility remains owned by result management.

## Future autonomous rules and stop

Rules include `minimum_fit`, approved `employers`, `job_families`, `locations`, `minimum_base`,
`daily_limit` and `total_limit`. Empty employer/family/location allowlists deny permission.
Limits conservatively count all reserved attempts, including failed and uncertain outcomes.
High fit cannot override a verified blocker. Sensitive questions require assisted review; legal
attestations remain unresolved and block dispatch.

Saving rules invalidates previous autonomy consent and independent-validation evidence.
Autonomous mode fails closed without both explicit user consent and independent-validation
evidence bound to the exact policy, and an independently validated authorized transport.
The HTTP API exposes neither evidence-installation hook. Offline integration hooks are for
a separately reviewed real workflow; synthetic tests are **not** independent validation.
There is currently no real transport, approval or independent validation enabling autonomy.

Emergency stop prevents further dispatches, including approved ones. It cannot undo an
in-flight external request. Clearing the stop neither approves nor submits anything.
Historical receipt recording is allowed because it transmits no application data.

## Private API contract

All routes use the existing local browser session; POST additionally requires matching Origin
and `X-CSRF-Token`. Responses and Word downloads have `Cache-Control: no-store`. Never cache
authenticated HTML, candidate facts, answers, approvals or résumé artifacts offline.

`GET /api/application-agent` returns:

```json
{
  "settings": {"mode": "assisted", "emergency_stop": false, "policy": {}, "autonomy_approval": null, "independent_validation": null},
  "capabilities": {"preparation": true, "manual_confirmation": true, "assisted_handoff": true,
                   "handoff": "…", "methods": {"greenhouse": {"label": "Greenhouse", "submission": {"available": false, "status": "employer_credential_required"}, "requires": "…", "documentation": "…", "question_discovery": "read_only"}},
                   "question_discovery": {"greenhouse": {"mode": "read_only", "sends_candidate_data": false}},
                   "real_submission": false, "live_form_completion": false, "authorized_transports": [], "autonomous_submission": false,
                   "factual_review": {"acknowledgement_required": true, "contradiction_blocks_approval": true, "semantic_verification": false, "scope": "…"}},
  "drafts": [],
  "candidate_verified": false,
  "approved_tracks": [],
  "question_sources": [],
  "report_available": true,
  "audit": []
}
```

Capabilities also describe live form filling as unavailable. Verification summary flags do
not imply current eligibility; preparation checks the actual source bytes.
`question_sources` lists the newest fetched question set per posting: `{id, job_key, source: {kind,
url, board_token, job_id, fetched_at, documentation, response_sha256, response_bytes}, schema_digest,
questions}`. A draft prepared from one has `snapshot.questions_source` (the same metadata plus
`evidence_id` and `schema_digest`) and, when a newer different set exists, `source_update: {id, digest}`.
Each draft has `id`, `job_key`, `identity`, `revision`, `state`, `digest` and `snapshot`;
the snapshot includes job/profile binding, verified candidate/template versions, résumé
version/hash/audit, question inventory, exact answers and preparation mode. Queue responses
include current `blockers` and `stale`, plus:

* `review`: `{version, digest, items, contradictions, verified_scope, requires_acknowledgement, keyword_check_only, note}`
  for the exact snapshot (see "Résumé and answer review"); `verified_scope` is `{state, basis}` with `state`
  `explicit_none`, `not_established` or `absent`. Each item is `{id, kind, severity, where, label, text,
  basis, claims?, previous?, message?}`; `severity` is `contradiction` (listed first; blocks) or `review`.
  Send `review.digest` with the approval of that snapshot whenever `requires_acknowledgement` is true. It is derived from the
  snapshot, so it changes whenever the snapshot does; never cache it.

* `attempt`: `null`, or `{id, revision, digest, method, state, created_at, receipt}` for the recorded
  receipt/dispatch (`receipt` holds the confirmation id, evidence, confirmation method and operating mode).
  `revision`/`digest` identify the exact snapshot that was confirmed, which can be an earlier handed-off revision.
* `handoff`: `{packet, awaiting_receipt, warnings, current}`. `awaiting_receipt` lists
  `{draft_id, revision, digest, recorded_at}` hand-offs without a receipt; `warnings` are plain-text notices about
  other outstanding hand-offs for the requisition; `current` says a hand-off exists for the current digest;
  `packet` is `null` unless the draft is approved, has a current hand-off, every safety gate is clear and the
  emergency stop is off. A packet is `{draft_id, revision, digest, employer, title, method, apply_url,
  resume: {version, track, sha256}, fields: [{id, label, required, kind, options, hidden, unsupported, status
  (answer|declined|resume_file|alternative|blank), value}], instructions}`.

States are `review`, `approved`, `unconfirmed`, `failed` and `confirmed`; only confirmed receipt
processing advances Applied. A hand-off never changes the state.

`POST /api/application-agent` accepts these actions (unknown fields are rejected):

| Action | Fields besides `action` |
|---|---|
| `verify_candidate` | `facts`: `{field: {value, evidence}}`; `attestation`: complete career-source review |
| `approve_template` | `track`, `attestation`: exact master/template review |
| `verify_posting` | `job_key`, boolean `available`, `not_applied: true`, `evidence` |
| `fetch_questions` | `job_key` only: read-only Greenhouse schema for that eligible, active/current saved posting |
| `prepare` | `job_key`, `attestation` and either `questions` (manual inventory) or `source_id` + `source_digest` (reviewed fetched set), optional `track`; supplying both is rejected |
| `refresh_questions` | `id`, `digest`, `source_id`, `source_digest`, `attestation`: adopt the newest reviewed set as a new revision |
| `edit` | `id`, `digest`, `answers`: `{question_id: {value, evidence, reviewed}}` or, for optional questions and alternative-group members, `{declined: true, evidence, reviewed}`; complete edited answer map. A multi-select `value` is a list of distinct options |
| `approve` | `selections`: 1–100 `{id, digest}` items, atomic; each also needs `review` (the draft's `review.digest`) when `review.requires_acknowledgement` is true |
| `handoff` | `id`, `digest`: prepare the assisted hand-off packet for an approved snapshot (active/current result required; no URL or other field is accepted) |
| `confirm_manual` | `id`, `digest`, `confirmation`: `{confirmation_id, evidence, submitted_digest, reviewed: true}`; `digest` is the current snapshot or an earlier approved revision that was handed off |
| `configure` | `mode` and/or complete `policy`; requesting autonomous mode is locked |
| `emergency_stop` | `enabled`: boolean |
| `submit` | `id`, `digest`; explicitly unavailable because no authorized transport is installed |

Questions have `id`, `label`, boolean `required` (default true), optional verified candidate
`field`, `kind` (`ordinary`, `sensitive`, `legal`) and `options`. Sensitive/legal label detection
can elevate ordinary declarations; it never downgrades explicitly marked sensitive questions.
Sensitive/legal answers are not populated automatically even when a matching candidate field exists.
Questions read from a source additionally carry `multiple`, `any_of` (aggregate-alternative group),
`satisfied_by` (`resume_artifact`), `unsupported` (reason, empty when answerable), `hidden` and
`source: {group, name, type, values?, unsupported_options?, compliance_type?, retention_days?, notice?,
demographic_data_consent_applies?, unrecognised_keys?}`.
Manually supplied inventories cannot set these fields.

`GET /application-agent-resume?id=<draft-id>&revision=<positive-integer>` downloads immutable
revision bytes, even if the original generated file was changed or removed.

Expected HTTP errors: 401 session missing, 403 Origin/CSRF failure, 409 unresolved/stale/safety
gate, 400 malformed JSON, 413 request exceeds 128 KiB, 415 non-JSON POST, 503 persistence/state
unavailable. After an uncertain response, reload the queue rather than blindly repeating a send.

## Integration and verification

The panel is a direct `.main-content > section#application-agent` with
`data-mobile-label="Application review"` and an entry in `northstar_ui.NAVIGATION_SCRIPT`.
Shared dashboard changes are restricted to imports, style/nav/panel/script slots, authenticated
GET/POST routes and the request-size limit. No lifecycle migrations or result-visibility storage
are replaced.

`application_agent_ui.action` and `.payload` accept the trusted `result_report` callback.
When integrating result management, pass `job_results.result_report` plus authoritative
confirmed ledger keys from the dashboard to **both** routes. Preparation/dispatch and question discovery/refresh require
active/current results and approval requires active results. Client result flags are never
application history authority. Historical receipt recording does not require an active/current
result and never changes its visibility.

Focused tests use explicitly approved synthetic fixtures and isolated SQLite databases. The
application tests install a guard so any accidental real network request fails the test:

```sh
python -m unittest test_application_agent test_greenhouse_questions -q
python -m unittest discover -q
```

For the real headless UI check, if Playwright and Chromium or Microsoft Edge are installed:

```sh
python check_application_agent_ui.py
```

It exercises default assisted mode, candidate/template review, preparation, legal-question pause,
the résumé and answer review (the headline and free-text answers shown, an acknowledgement an edit
clears, and a résumé contradicting a verified no-direct-reports fact blocking individual and bulk
approval even when acknowledged),
answer editing, bulk approval, the assisted hand-off packet (employer link opening in a new tab with
`noopener noreferrer`, exact résumé download, copy-only answers, honest provider limits, touch-sized buttons and no
horizontal overflow at 390px) and a synthetic manual receipt that closes the packet, then emergency stop, then a separate
Greenhouse scenario (fake in-process question source): fetch, per-question review, unsupported/
sensitive/hidden/consent pauses, prepare-from-reviewed-set, approval, schema-change invalidation,
attested refresh to a new revision and 390px layout. At 390px it also checks that the source card's
exact evidence is preserved in its closed-by-default disclosure, that the disclosure has a touch-sized
target, that the first question starts near the top of the card and that nothing overflows horizontally.
It runs under the existing CSP with all non-local
requests blocked, closes its browser/server and cleans its isolated fixtures. Fake rendering, a fake
question source and synthetic receipts do not validate real employer submission, real Greenhouse
responses, authoritative candidate documents or autonomous operation.
