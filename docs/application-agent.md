# Application preparation and approval

The **Application review** view is a local preparation and review queue, not a live employer
form-filling service. Assisted mode is the default. Manual preparation is also available.
**No real submission transport is installed and autonomous submission is disabled.**
Discovery adapters do not imply application API authorization.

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
   Closed/unverified postings, unresolved geography, insufficient verified compensation,
   qualification blockers, conflicting information and previous applications remain blocked.
4. Enter the complete application-question inventory from the employer form and attest to its
   completeness. Required questions are identified explicitly; ordinary supported fields
   can be populated from verified candidate facts. Unknown questions remain unresolved.
   Sensitive and legal questions are never automatically answered and require explicit
   review of their exact answer and evidence, including optional disclosures.
5. Prepare a tailored résumé. The existing résumé engine is used without changing its factual,
   formatting or two-page validation. It copies source text rather than generating career
   claims. Failed or unvalidated rendering cannot produce a submission-ready draft.
6. Review the immutable Word snapshot, comparison, candidate/template versions, job evidence
   and answers. Edit answers with factual evidence and explicit review. To revise the résumé,
   edit/import the master, verify its source evidence, approve the new bytes and prepare again.
   Changing a generated file does not change the stored snapshot and invalidates submission
   eligibility. Individual and bulk approvals identify the exact reviewed digest.

Bulk approval is atomic: one stale or blocked selection rejects the entire batch. Approving
an application never submits it or marks it Applied. Relevant candidate, template, profile,
job, answer or résumé changes prevent use of old approvals. Editing an answer creates a
new immutable revision and returns the draft to review.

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
High fit cannot override a verified blocker. Sensitive/legal questions require assisted review.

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
  "capabilities": {"preparation": true, "manual_confirmation": true, "real_submission": false, "authorized_transports": [], "autonomous_submission": false},
  "drafts": [],
  "candidate_verified": false,
  "approved_tracks": [],
  "report_available": true,
  "audit": []
}
```

Capabilities also describe live form filling as unavailable. Verification summary flags do
not imply current eligibility; preparation checks the actual source bytes.
Each draft has `id`, `job_key`, `identity`, `revision`, `state`, `digest` and `snapshot`;
the snapshot includes job/profile binding, verified candidate/template versions, résumé
version/hash/audit, question inventory, exact answers and preparation mode. Queue responses
include current `blockers` and `stale`. States are `review`, `approved`, `unconfirmed`,
`failed` and `confirmed`; only confirmed receipt processing advances Applied.

`POST /api/application-agent` accepts these actions (unknown fields are rejected):

| Action | Fields besides `action` |
|---|---|
| `verify_candidate` | `facts`: `{field: {value, evidence}}`; `attestation`: complete career-source review |
| `approve_template` | `track`, `attestation`: exact master/template review |
| `verify_posting` | `job_key`, boolean `available`, `not_applied: true`, `evidence` |
| `prepare` | `job_key`, `questions`, optional `track`, `attestation`: complete employer-question review |
| `edit` | `id`, `digest`, `answers`: `{question_id: {value, evidence, reviewed}}`; complete edited answer map |
| `approve` | `selections`: 1–100 `{id, digest}` items, atomic |
| `confirm_manual` | `id`, `digest`, `confirmation`: `{confirmation_id, evidence, submitted_digest, reviewed: true}` |
| `configure` | `mode` and/or complete `policy`; requesting autonomous mode is locked |
| `emergency_stop` | `enabled`: boolean |
| `submit` | `id`, `digest`; explicitly unavailable because no authorized transport is installed |

Questions have `id`, `label`, boolean `required` (default true), optional verified candidate
`field`, `kind` (`ordinary`, `sensitive`, `legal`) and `options`. Sensitive/legal label detection
can elevate ordinary declarations; it never downgrades explicitly marked sensitive questions.
Sensitive/legal answers are not populated automatically even when a matching candidate field exists.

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
confirmed ledger keys from the dashboard to **both** routes. Preparation/dispatch require
active/current results and approval requires active results. Client result flags are never
application history authority. Historical receipt recording does not require an active/current
result and never changes its visibility.

Focused tests use explicitly approved synthetic fixtures and isolated SQLite databases:

```sh
python -m unittest test_application_agent -q
python -m unittest discover -q
```

For the real headless UI check, if Playwright and Chromium or Microsoft Edge are installed:

```sh
python check_application_agent_ui.py
```

It exercises default assisted mode, candidate/template review, preparation, legal-question pause,
answer editing, bulk approval, a synthetic manual receipt, emergency stop and 390px layout,
under the existing CSP with all non-local requests blocked. It closes its browser/server and
cleans its isolated fixtures. Fake rendering and receipts do not validate real employer submission,
authoritative candidate documents or autonomous operation.
