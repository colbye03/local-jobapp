"""Application-agent HTTP contract and progressively enhanced, local review panel.

All job and file paths come from trusted server state, never the request. The only network read is the
documented read-only Greenhouse question schema for a known saved posting (see ``greenhouse_questions``).
No submission adapter is installed: the supported route is an assisted hand-off the user completes on the
employer's own page (see ``application_methods``).
"""

import copy
import json
from pathlib import Path

import application_agent as agent
import application_methods
import application_review
import candidate_profile
import greenhouse_questions
import job_fit
import job_validation
import northstar_db
import resume_engine

MAX_POST = 128 * 1024
STYLE = """
#application-agent pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:32rem;overflow:auto}
#application-agent code{overflow-wrap:anywhere}
#application-agent input:not([type=checkbox]),#application-agent textarea{max-width:100%;box-sizing:border-box}
#application-agent .card{margin:16px 0}
#application-agent .agent-source-status{margin:6px 0 10px}
#application-agent .agent-source-evidence{margin:8px 0 12px}
#application-agent .agent-source-evidence>summary,#application-agent li>details>summary{padding:12px 0;cursor:pointer}
#application-agent .agent-source-evidence dl{margin:0;display:grid;gap:2px 0}
#application-agent .agent-source-evidence dt{font-weight:600;margin-top:10px}
#application-agent .agent-source-evidence dd{margin:0;overflow-wrap:anywhere}
#application-agent .agent-handoff{margin:12px 0}
#application-agent .agent-handoff>summary{padding:12px 0;cursor:pointer}
#application-agent .agent-packet ul{padding-left:18px}
#application-agent .agent-packet li{margin:10px 0}
#application-agent .agent-packet textarea{display:block;width:100%;margin:6px 0}
#application-agent .agent-packet .button{min-height:44px;box-sizing:border-box;display:inline-flex;align-items:center;margin:4px 6px 4px 0}
#application-agent .agent-review{margin:12px 0}
#application-agent .agent-review li{margin:8px 0;overflow-wrap:anywhere}
#application-agent .agent-review label{display:flex;gap:10px;align-items:flex-start;min-height:44px;padding:8px 0}
#application-agent .agent-review label input{width:auto;flex:none;margin:2px 0 0}
"""
ACTION_FIELDS = {
    "configure": {"mode", "policy"}, "emergency_stop": {"enabled"},
    "verify_candidate": {"facts", "attestation"}, "approve_template": {"track", "attestation"},
    "verify_posting": {"job_key", "available", "not_applied", "evidence"},
    "fetch_questions": {"job_key"}, "handoff": {"id", "digest"},
    "prepare": {"job_key", "questions", "track", "attestation", "source_id", "source_digest"},
    "refresh_questions": {"id", "digest", "source_id", "source_digest", "attestation"},
    "edit": {"id", "digest", "answers"}, "approve": {"selections"},
    "confirm_manual": {"id", "digest", "confirmation"}, "submit": {"id", "digest"},
}
CAPABILITIES = {
    "preparation": True, "manual_confirmation": True, "assisted_handoff": True,
    "handoff": application_methods.HANDOFF,
    "question_discovery": {"greenhouse": {
        "mode": "read_only", "sends_candidate_data": False, "documentation": greenhouse_questions.DOCUMENTATION,
        "scope": "Eligible saved Greenhouse postings only; documented anonymous question schema read."}},
    "methods": application_methods.matrix(),
    "authorized_transports": [], "real_submission": False, "live_form_completion": False,
    "factual_review": {"acknowledgement_required": True, "contradiction_blocks_approval": True,
                       "semantic_verification": False,
                       "scope": "Keyword review of the headline, tailored résumé slots and answers against verified "
                                "facts. Factual and unrecognized answers need an exact verified candidate fact except "
                                "for narrowly recognized subjective responses; a "
                                "specific people-management claim conflicting with verified no-direct-reports facts "
                                "also blocks. This does not prove a statement is true or detect every claim."},
    "form_completion": "Local verified-answer preparation only; no live employer form filling.",
    "autonomous_submission": False,
    "limitation": "No real employer submission integration is installed. Greenhouse, Lever, Ashby and "
                  "SmartRecruiters document application-submission APIs only for credentials the employer "
                  "(or SmartRecruiters) issues, which Northstar does not hold; Greenhouse question discovery is "
                  "read-only. Use the assisted hand-off: Northstar prepares the reviewed answers and exact résumé, "
                  "and you complete CAPTCHA, sign-in, restricted forms and the final submission on the employer site.",
}


def saved_jobs(latest, db=None, result_report=None, confirmed_keys=()):
    report = json.loads(Path(latest).read_text("utf-8"))
    if result_report is not None:
        report = result_report(report, db, confirmed_keys=confirmed_keys)
    return {job["job_key"]: job for job in report.get("jobs", []) if job.get("job_key")}


def verify_posting(db, job, data):
    if type(data.get("available")) is not bool or data.get("not_applied") is not True:
        raise agent.AgentError("Explicitly review posting availability and application history.")
    with agent.session(db) as connection:
        duplicates = agent.duplicate_blockers(connection, agent.identity(job), job["job_key"])
    if job.get("application_status") == "confirmed" or duplicates:
        raise agent.AgentError("The posting already has a confirmed or uncertain application. "
                               + " ".join(duplicates))
    if job.get("application_status") == "possible":
        raise agent.AgentError("Matching application email or role evidence exists for this posting, so it cannot "
                               "be marked not applied here. Resolve that evidence in the application history first.")
    body = {"job_digest": agent.digest(agent.job_binding(job)), "available": data["available"],
            "not_applied": True, "checked_at": northstar_db.now(),
            "evidence": agent.text(data.get("evidence"), "Employer posting verification evidence")}
    with agent.session(db) as connection, agent.transaction(connection):
        agent.add_evidence(connection, "posting:" + job["job_key"], body)


def current_job(db, job, profile, directory):
    result = copy.deepcopy(job)
    with agent.session(db) as connection:
        posting = agent.evidence(connection, "posting:" + job["job_key"])
    if posting and posting["job_digest"] == agent.digest(agent.job_binding(job)):
        result["application_posting"] = {key: posting[key] for key in ("available", "checked_at", "evidence")}
        # Only an unknown history may be lifted by the user's explicit attestation. Confirmed applications and
        # possible matches (application email/role evidence) stay as the saved-report screening found them.
        if result.get("application_status") in (None, "", "unknown"):
            result["application_status"] = "user_not_applied"
    # Preserve the repository's active screening policy, including Phase 2 refinements.
    result["validation"] = job_validation.screen(result, result.get("user_review"))
    result["fit"] = job_fit.evaluate(result, profile, job_fit.cached_corpus(directory),
                                     result.get("application_status"))
    return result


def payload(db=None, *, latest=None, directory=None, profile_path=None, result_report=None, confirmed_keys=()):
    directory = Path(directory or resume_engine.RESUME_DIRECTORY)
    drafts = agent.queue(db)
    for draft in drafts:
        draft["review"] = application_review.build(draft["snapshot"], draft["digest"])
    report_available = True
    if drafts and latest:
        try:
            jobs = saved_jobs(latest, db, result_report, confirmed_keys)
        except FileNotFoundError:
            jobs, report_available = {}, False
        profile = candidate_profile.load(profile_path)
        with agent.session(db) as connection:
            for draft in drafts:
                job = jobs.get(draft["job_key"])
                draft["blockers"] = (agent.draft_blockers(
                    connection, draft, current_job(db, job, profile, directory), profile, directory)
                    if job else ["Posting is missing from the current report."])
                if job and job.get("result_visibility", "active") != "active":
                    draft["blockers"].append("Result is not active; restore it before preparing or approving.")
                draft["stale"] = draft["state"] in ("review", "approved") and bool(draft["blockers"])
    with agent.session(db) as connection:
        candidate = agent.evidence(connection, "candidate")
        templates = {track: agent.evidence(connection, "template:" + track) for track in resume_engine.TRACKS}
        sources = agent.latest_sources(connection)
        stopped = agent.settings(connection)["emergency_stop"]
        for draft in drafts:
            draft["attempt"] = agent.attempt_summary(connection, draft)
            draft["handoff"] = agent.handoff_view(connection, draft, packet_allowed=(
                "blockers" in draft and not draft["blockers"] and not stopped))
    newest = {source["job_key"]: source for source in sources}
    for draft in drafts:
        used, latest = draft["snapshot"].get("questions_source"), newest.get(draft["job_key"])
        if used and latest and latest["schema_digest"] != used["schema_digest"] \
                and draft["state"] in ("review", "approved"):
            draft["source_update"] = {"id": latest["id"], "digest": latest["schema_digest"]}
    return {"settings": agent.settings(db), "capabilities": CAPABILITIES, "drafts": drafts,
            "report_available": report_available,
            "candidate_verified": bool(candidate),
            "approved_tracks": [track for track, entry in templates.items() if entry],
            "question_sources": sources,
            "audit": agent.history(db)}


def action(data, latest, db=None, *, directory=None, profile_path=None, confirmed_keys=(), result_report=None,
           question_fetcher=None):
    if not isinstance(data, dict):
        raise agent.AgentError("Expected one application-agent action.")
    directory = Path(directory or resume_engine.RESUME_DIRECTORY)
    name = data.get("action")
    if name not in ACTION_FIELDS or set(data) - (ACTION_FIELDS[name] | {"action"}):
        raise agent.AgentError("Unsupported application action or fields.")
    if name == "configure":
        if not {"mode", "policy"} & set(data):
            raise agent.AgentError("Choose an operating mode or application rules.")
        agent.configure(db, mode=data.get("mode"), policy=data.get("policy"))
    elif name == "emergency_stop":
        if type(data.get("enabled")) is not bool:
            raise agent.AgentError("Emergency stop needs an explicit enabled boolean.")
        agent.configure(db, emergency_stop=data.get("enabled"))
    elif name == "verify_candidate":
        agent.verify_candidate(db, data.get("facts"), directory=directory,
                               review_attestation=data.get("attestation"))
    elif name == "approve_template":
        agent.approve_template(db, data.get("track"), directory=directory,
                               review_attestation=data.get("attestation"))
    elif name == "edit":
        agent.edit(db, data.get("id"), data.get("digest"), data.get("answers"))
    elif name == "confirm_manual":
        agent.confirm_manual(db, data.get("id"), data.get("digest"), data.get("confirmation"))
    elif name in ("verify_posting", "fetch_questions", "prepare", "refresh_questions", "approve", "submit", "handoff"):
        jobs = saved_jobs(latest, db, result_report, confirmed_keys)
        profile = candidate_profile.load(profile_path)
        if name == "approve":
            if not isinstance(data.get("selections"), list):
                raise agent.AgentError("Provide reviewed approval selections.")
            relevant = {draft["job_key"] for draft in agent.queue(db)
                        if draft["id"] in {item.get("id") for item in data.get("selections", [])
                                           if isinstance(item, dict)}}
            if relevant & set(confirmed_keys):
                raise agent.AgentError("A selected requisition is confirmed in the application ledger.")
            if any(jobs[key].get("result_visibility", "active") != "active" for key in relevant if key in jobs):
                raise agent.AgentError("Restore inactive results before approving their applications.")
            current = {key: current_job(db, jobs[key], profile, directory) for key in relevant if key in jobs}
            agent.approve(db, data.get("selections"), current, profile, directory=directory)
        else:
            key = data.get("job_key")
            if name in ("submit", "refresh_questions", "handoff"):
                key = agent.get_draft(db, data.get("id"))["job_key"]
            if key not in jobs:
                raise agent.AgentError("Select a posting from the current saved report.")
            if key in set(confirmed_keys):
                raise agent.AgentError("This requisition is confirmed in the application ledger.")
            if name in ("prepare", "submit", "handoff", "fetch_questions", "refresh_questions") and (
                    jobs[key].get("result_visibility", "active") != "active"
                    or jobs[key].get("result_in_latest", True) is not True):
                raise agent.AgentError("Prepare/dispatch only active results from the current report; restore first.")
            if name == "verify_posting":
                verify_posting(db, jobs[key], data)
            else:
                job = current_job(db, jobs[key], profile, directory)
                reference = None
                if name != "submit" and ("source_id" in data or "source_digest" in data):
                    reference = {"id": data.get("source_id"), "digest": data.get("source_digest")}
                if name == "fetch_questions":
                    agent.fetch_questions(db, job, profile, fetcher=question_fetcher)
                elif name == "prepare":
                    agent.prepare(db, job, profile, data.get("questions"), directory=directory,
                                  track=data.get("track"), questions_attestation=data.get("attestation"),
                                  questions_source=reference)
                elif name == "refresh_questions":
                    agent.refresh_questions(db, data.get("id"), data.get("digest"), reference, job,
                                            data.get("attestation"))
                elif name == "handoff":
                    agent.handoff(db, data.get("id"), data.get("digest"), job, profile, directory=directory)
                else:
                    agent.dispatch(db, data.get("id"), data.get("digest"), job, profile, directory=directory,
                                   transport=None)
    else:
        raise agent.AgentError("Unsupported application-agent action.")
    return payload(db, latest=latest, directory=directory, profile_path=profile_path,
                   result_report=result_report, confirmed_keys=confirmed_keys)


def section():
    return """
<section id="application-agent" class="section" data-mobile-label="Application review">
<h2>Application preparation &amp; approval</h2>
<div class="notice"><strong>Assisted by default. No automatic applications.</strong>
Only reviewed factual information and explicitly approved master/template bytes may be used.
Derived masters are not approved. Real submission integrations are unavailable: after you approve a snapshot,
prepare an assisted hand-off and complete CAPTCHA, sign-in and the final submission yourself on the employer site.</div>
<details><summary>Submission methods and access requirements</summary><div id="application-agent-methods"></div></details>
<p id="application-agent-message" role="status" aria-live="polite">Load the application queue to review local drafts.</p>
<div class="actions">
<button class="button" id="application-agent-refresh" type="button">Load queue</button>
<label>Operating mode <select id="application-agent-mode"><option value="assisted">Assisted (default)</option>
<option value="manual">Manual preparation</option><option value="autonomous" disabled>Autonomous (locked)</option></select></label>
<button class="button" id="application-agent-save-mode" type="button">Save mode</button>
<button class="button" id="application-agent-stop" type="button">Emergency stop</button>
<button class="button" id="application-agent-resume" type="button">Clear emergency stop</button>
</div>
<details><summary>Verified candidate information</summary>
<p>Review all career source documents and provide verified name/email plus any other supported form fields.
Each field needs its value and verification evidence. This is explicit user verification, not model verification.</p>
<form id="application-agent-candidate"><label>Verified facts (JSON)
<textarea name="facts" rows="8" required spellcheck="false"
placeholder='{"name":{"value":"Your verified name","evidence":"Reviewed source"},"email":{"value":"you@example.com","evidence":"Verified contact"}}'></textarea></label>
<label>Career-source review attestation <textarea name="attestation" required rows="2"></textarea></label>
<button class="button" type="submit">Verify candidate and career sources</button></form></details>
<details><summary>Approve an authoritative master/template</summary>
<p>Import the approved GovCIO formatting template and selected master in Résumé studio first.
Review both documents, including every master claim. Importing a file alone does not approve it.</p>
<form id="application-agent-template"><label>Master track <select name="track">
<option value="architecture">Architecture</option><option value="solutions">Solutions / presales</option>
<option value="data-engineering">Data engineering</option><option value="applied-ai">Applied AI</option>
</select></label><label>Master/template review attestation <textarea name="attestation" required rows="2"></textarea></label>
<button class="button" type="submit">Approve exact master/template bytes</button></form></details>
<details><summary>Verify a saved posting</summary>
<form id="application-agent-posting"><label>Saved job key <input name="job_key" required maxlength="300"></label>
<label>Employer availability and history evidence <textarea name="evidence" required rows="2"></textarea></label>
<label><input type="checkbox" name="available" required> I checked that the employer still accepts this posting</label>
<label><input type="checkbox" name="not_applied" required> I checked my complete history and have not applied</label>
<button class="button" type="submit">Record posting/history verification</button></form></details>
<details><summary>Fetch official application questions (Greenhouse, read-only)</summary>
<p>For an eligible, verified saved Greenhouse posting, Northstar reads the employer's published question list from
Greenhouse's documented public Job Board API. The request names only the board and posting already in your saved
result; no résumé, answers or personal information are sent, and nothing is submitted. Unsupported question types
stay unresolved. Sensitive, legal, consent, demographic and hidden location questions always need your explicit
answer (or an explicit decline when optional). Submitting to Greenhouse needs an employer API key that Northstar
does not hold, so you complete the real application yourself on the employer site.</p>
<form id="application-agent-fetch"><label>Saved job key <input name="job_key" required maxlength="300"></label>
<button class="button" type="submit">Fetch question schema (read-only)</button></form>
<div id="application-agent-sources"></div></details>
<details><summary>Prepare a saved posting from a manual question inventory</summary>
<p>Use this when the employer is not on Greenhouse or its questions could not be read.</p>
<form id="application-agent-prepare"><label>Saved job key <input name="job_key" required maxlength="300"></label>
<label>Complete employer question inventory (JSON)
<textarea name="questions" required rows="6" spellcheck="false"
placeholder='[{"id":"name","label":"Full name","required":true,"field":"name"},{"id":"email","label":"Email","required":true,"field":"email"}]'></textarea></label>
<label>Complete form/question review attestation <textarea name="attestation" required rows="2"></textarea></label>
<button class="button" type="submit">Prepare factual tailored résumé and answers</button></form></details>
<p class="muted">To revise a résumé, edit and import the approved master in Résumé studio, verify its source evidence,
approve its new bytes and prepare again. Editing a generated file invalidates its approval.
Answer edits below also require fresh review and approval.</p>
<details><summary>Future autonomous rules (remain disabled)</summary>
<p>Rule changes invalidate any previous autonomy consent and validation.
Only independently validated, explicitly approved authorized workflows could ever enable autonomous dispatch.</p>
<form id="application-agent-rules"><label>Rules (JSON) <textarea name="policy" required rows="8" spellcheck="false"></textarea></label>
<button class="button" type="submit">Save disabled autonomous rules</button></form></details>
<div class="actions"><button class="button" id="application-agent-approve-selected" type="button">Approve selected exact snapshots</button></div>
<div id="application-agent-queue"></div>
<details><summary>Complete application audit history</summary><pre id="application-agent-audit"></pre></details>
</section>"""


SCRIPT = r"""
const agentRoot = document.getElementById('application-agent');
if (agentRoot) {
  let agentState = null;
  const agentMessage = document.getElementById('application-agent-message');
  const agentEscape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  async function agentRequest(data) {
    const response = data ? await fetch('/api/application-agent', {
      method:'POST', headers:{'Content-Type':'application/json','X-CSRF-Token':csrf}, body:JSON.stringify(data)
    }) : await fetch('/api/application-agent', {cache:'no-store'});
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || 'Application action failed.');
    agentState = body;
    renderAgent();
  }
  async function agentRun(callback) {
    agentMessage.textContent = 'Working locally...';
    try { await callback(); agentMessage.textContent = 'Local queue updated. No automatic submission occurred.'; }
    catch (error) { agentMessage.textContent = error.message; }
  }
  function questionSummary(q) {
    const parts = [q.required ? 'required' : 'optional', q.kind, q.source ? (q.source.type || 'unknown type') : 'manual'];
    if (q.hidden) parts.push('hidden field');
    if (q.multiple) parts.push('multi-select');
    if (q.any_of) parts.push('at least one alternative');
    if (q.satisfied_by) parts.push('satisfied by the reviewed résumé file');
    if (q.source && q.source.unsupported_options) parts.push('free-form option(s) not supported locally');
    if (q.source && q.source.retention_days !== undefined) parts.push('data retained ' + q.source.retention_days + ' days');
    if (q.source && q.source.unrecognised_keys) parts.push('unrecognised requirement(s): ' + q.source.unrecognised_keys.join(', '));
    const options = q.options.length ? ' [' + q.options.map(agentEscape).join(' | ') + ']' : '';
    const unsupported = q.unsupported ? ' - <em>' + agentEscape(q.unsupported) + ' Unresolved until you answer or decline.</em>' : '';
    const notice = q.source && q.source.notice ? '<details><summary>Employer notice</summary>' + agentEscape(q.source.notice) + '</details>' : '';
    return '<li><strong>' + agentEscape(q.label) + '</strong> (' + parts.map(agentEscape).join(', ') + ')' + options + unsupported + notice + '</li>';
  }
  function agentTime(iso) {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? String(iso) : date.toLocaleString(undefined,
      {year:'numeric', month:'short', day:'numeric', hour:'numeric', minute:'2-digit', timeZoneName:'short'});
  }
  function sourceEvidence(source) {
    const meta = source.source;
    const rows = [['Saved job key', source.job_key], ['Source URL', meta.url], ['Fetched at (exact)', meta.fetched_at],
      ['Question schema digest', source.schema_digest], ['Response SHA-256', meta.response_sha256],
      ['Response size', meta.response_bytes + ' bytes'], ['Evidence record', '#' + source.id],
      ['Documentation', meta.documentation]];
    return '<details class="agent-source-evidence"><summary>Source evidence &amp; audit</summary><dl>' +
      rows.map(([name, value]) => '<dt>' + agentEscape(name) + '</dt><dd><code>' + agentEscape(value) + '</code></dd>').join('') +
      '</dl></details>';
  }
  function renderSources() {
    document.getElementById('application-agent-sources').innerHTML = (agentState.question_sources || []).map(source => {
      const meta = source.source;
      const required = source.questions.filter(q => q.required).length;
      const review = source.questions.filter(q => q.kind !== 'ordinary' || q.unsupported).length;
      return `
      <article class="card" data-source-id="${agentEscape(source.id)}">
        <h3>Greenhouse questions: ${agentEscape(meta.board_token)}</h3>
        <p class="agent-source-status"><strong>Read-only</strong> - no candidate data sent - posting ${agentEscape(meta.job_id)} - fetched ${agentEscape(agentTime(meta.fetched_at))}<br>
        ${source.questions.length} fields - ${required} marked required - ${review} need your explicit review</p>
        ${sourceEvidence(source)}
        ${meta.ai_disclosure ? `<p><strong>Employer AI disclosure:</strong> ${agentEscape(meta.ai_disclosure.text || 'Included without text.')}${meta.ai_disclosure.opt_out_url ? ' (opt-out link: ' + agentEscape(meta.ai_disclosure.opt_out_url) + ')' : ''} Review it yourself; Northstar does not opt in or out for you.</p>` : ''}
        <ul>${source.questions.map(questionSummary).join('')}</ul>
        <label>Review attestation <textarea class="agent-source-attestation" rows="2"></textarea></label>
        <label><input type="checkbox" class="agent-source-reviewed"> I reviewed every question above, including unsupported, sensitive, legal, consent, demographic and hidden fields</label>
        <button type="button" class="button" data-agent-source="prepare">Prepare from this reviewed question set</button>
      </article>`;
    }).join('') || '<p>No employer question sets have been fetched.</p>';
    document.querySelectorAll('#application-agent-sources [data-agent-source]').forEach(button => button.addEventListener('click', () => agentRun(async () => {
      const card = button.closest('[data-source-id]');
      const source = agentState.question_sources.find(item => String(item.id) === card.dataset.sourceId);
      if (!card.querySelector('.agent-source-reviewed').checked) throw new Error('Review every fetched question first.');
      await agentRequest({action:'prepare', job_key:source.job_key, source_id:source.id, source_digest:source.schema_digest,
        attestation:card.querySelector('.agent-source-attestation').value});
    })));
  }
  function methodsHtml() {
    const methods = agentState.capabilities.methods || {};
    const needs = {employer_credential_required: 'needs a credential the employer issues, which Northstar does not hold',
                   no_authorized_method: 'no authorized method is implemented'};
    return '<p>' + agentEscape(agentState.capabilities.handoff) + '</p><ul>' + Object.values(methods).map(method =>
      '<li><strong>' + agentEscape(method.label) + '</strong> - submission unavailable (' +
      agentEscape(needs[method.submission.status] || method.submission.status) + '). ' + agentEscape(method.requires) +
      (/^https:\/\//.test(method.documentation) ? ' <a href="' + agentEscape(method.documentation) + '" target="_blank" rel="noopener noreferrer">Documentation</a>' : '') +
      '</li>').join('') + '</ul>';
  }
  function packetHtml(draft, packet) {
    const link = /^https:\/\//.test(packet.apply_url) ? packet.apply_url : '';
    const download = '/application-agent-resume?id=' + encodeURIComponent(draft.id) + '&revision=' + draft.revision;
    const status = {answer:'Reviewed answer', declined:'Declined (reviewed) - leave blank',
      resume_file:'Satisfied by the reviewed résumé file', alternative:'Alternative - not needed', blank:'Optional - leave blank'};
    const fields = packet.fields.map(field => {
      const multiple = Array.isArray(field.value);
      const values = multiple ? field.value : [field.value ?? ''];
      const copies = values.map((value, index) => '<div class="agent-answer-value"><textarea class="agent-copy-source" readonly rows="2" aria-label="' +
        agentEscape((multiple ? 'Selected option ' + (index + 1) + ' for ' : 'Answer for ') + field.label) + '">' +
        agentEscape(value) + '</textarea><button type="button" class="button agent-copy">' +
        (multiple ? 'Copy selected option' : 'Copy answer') + '</button></div>').join('');
      return '<li><strong>' + agentEscape(field.label) + '</strong> (' + (field.required ? 'required' : 'optional') +
        (field.kind !== 'ordinary' ? ', ' + agentEscape(field.kind) : '') + (field.hidden ? ', hidden field' : '') + ') - ' +
        agentEscape(status[field.status] || field.status) +
        (field.status === 'answer' ? (multiple ? '<p>Select each reviewed option separately on the employer form.</p>' : '') + copies : '') + '</li>';
    }).join('');
    return '<div class="agent-packet"><p>' + (link ? '<a class="button" href="' + agentEscape(link) + '" target="_blank" rel="noopener noreferrer">Open ' + agentEscape(packet.employer) + ' application page</a> ' : '<strong>No verified employer link.</strong> ') +
      '<a class="button" href="' + agentEscape(download) + '" target="_blank" rel="noopener">Download the exact résumé</a></p>' +
      '<p class="muted">Northstar cannot submit to ' + agentEscape(packet.method.label) + ': ' + agentEscape(packet.method.submission.requires) + '</p>' +
      '<ol>' + packet.instructions.map(item => '<li>' + agentEscape(item) + '</li>').join('') + '</ol>' +
      '<p>Résumé v' + agentEscape(packet.resume.version) + ' - SHA-256 <code>' + agentEscape(packet.resume.sha256) + '</code></p>' +
      '<ul>' + fields + '</ul></div>';
  }
  function handoffHtml(draft) {
    const hand = draft.handoff || {warnings: [], packet: null, awaiting_receipt: [], current: false};
    const warnings = hand.warnings.map(item => '<div class="notice"><p>' + agentEscape(item) + '</p></div>').join('');
    const prepare = draft.state === 'approved' ? '<button type="button" class="button" data-agent-action="handoff">' +
      (hand.current ? 'Refresh assisted hand-off' : 'Prepare assisted hand-off') + '</button>' : '';
    const hidden = hand.current && !hand.packet ? '<p class="muted">A hand-off was prepared for this snapshot, but the packet is hidden while a safety gate is not clear or the emergency stop is on.</p>' : '';
    const waiting = hand.awaiting_receipt.length ? '<p>Awaiting your recorded employer confirmation: ' +
      hand.awaiting_receipt.map(item => 'revision ' + agentEscape(item.revision) + ' (handed off ' + agentEscape(agentTime(item.recorded_at)) + ')').join('; ') + '.</p>' : '';
    return '<details class="agent-handoff"' + (hand.packet ? ' open' : '') + '><summary>Assisted hand-off (you submit on the employer site)</summary>' +
      warnings + waiting + prepare + hidden + (hand.packet ? packetHtml(draft, hand.packet) : '') + '</details>';
  }
  function earlierTargets(draft) {
    const earlier = ((draft.handoff || {}).awaiting_receipt || []).filter(item => item.digest !== draft.digest);
    if (!earlier.length) return '';
    return '<label>Which hand-off did you submit? <select class="agent-confirm-target"><option value="' + agentEscape(draft.digest) +
      '">Current revision ' + agentEscape(draft.revision) + '</option>' + earlier.map(item => '<option value="' + agentEscape(item.digest) +
      '">Earlier revision ' + agentEscape(item.revision) + ' (handed off ' + agentEscape(agentTime(item.recorded_at)) + ')</option>').join('') +
      '</select></label>';
  }
  async function copyAnswer(button) {
    const source = button.parentElement.querySelector('.agent-copy-source');
    try { await navigator.clipboard.writeText(source.value); agentMessage.textContent = 'Answer copied. Paste it into the employer form yourself.'; }
    catch (error) { source.focus(); source.select(); agentMessage.textContent = 'Press Ctrl+C (or long-press) to copy the selected answer.'; }
  }
  function reviewHtml(draft) {
    const review = draft.review || {items: []};
    if (!review.items.length) return '';
    const labels = {compensation: 'Confirm attainable base pay', headline: 'Headline title taken from the posting', unverified_claim: 'Claim no verified fact mentions',
      unverified_qualification: 'Qualification answer needs verified candidate evidence',
      unverified_candidate_answer: 'Answer needs verified candidate evidence',
      user_attested_answer: 'Free-text answer (not verified)', contradiction: 'Contradicts a verified fact'};
    const list = review.items.map(entry => '<li data-review-kind="' + agentEscape(entry.kind) + '"><strong>' +
      agentEscape(labels[entry.kind] || entry.kind) + '</strong> - ' + agentEscape(entry.label) + ': <q>' + agentEscape(entry.text) + '</q>' +
      (entry.previous ? ' <span class="muted">(master headline: ' + agentEscape(entry.previous) + ')</span>' : '') +
      ((entry.claims || []).length ? ' <em>Matched: ' + entry.claims.map(claim => agentEscape(claim.text)).join('; ') + '</em>' : '') +
      '<br><span class="muted">' + agentEscape(entry.message || entry.basis) + '</span></li>').join('');
    return '<section class="agent-review" aria-label="Résumé and answer review"><h4>Review before approval</h4><p class="muted">' +
      agentEscape(review.note) + '</p><ul>' + list + '</ul><label><input type="checkbox" class="agent-review-ack"> ' +
      'I reviewed every item above for this exact snapshot and attest that my own statements are true</label></section>';
  }
  function approvalSelection(draft) {
    const review = draft.review || {};
    return review.requires_acknowledgement ? {id:draft.id, digest:draft.digest, review:review.digest} : {id:draft.id, digest:draft.digest};
  }
  function renderAgent() {
    renderSources();
    document.getElementById('application-agent-methods').innerHTML = methodsHtml();
    document.getElementById('application-agent-mode').value = agentState.settings.mode;
    document.getElementById('application-agent-rules').elements.policy.value = JSON.stringify(agentState.settings.policy,null,2);
    document.getElementById('application-agent-stop').disabled = agentState.settings.emergency_stop;
    document.getElementById('application-agent-resume').disabled = !agentState.settings.emergency_stop;
    document.getElementById('application-agent-queue').innerHTML = agentState.drafts.map(draft => {
      const s = draft.snapshot, q = encodeURIComponent(draft.job_key);
      const locked = ['confirmed','unconfirmed','failed'].includes(draft.state);
      const disabled = locked ? ' disabled' : '';
      const download = '/application-agent-resume?id='+draft.id+'&revision='+draft.revision;
      const comparison = '/resume-compare?id='+q+'&version='+s.resume.version;
      return `<article class="card" data-agent-id="${agentEscape(draft.id)}">
        <h3>${agentEscape(s.job.title)} - ${agentEscape(s.job.company)}</h3>
        <p>${agentEscape(draft.state)} - revision ${draft.revision} - ${agentEscape(s.mode)}
        ${draft.stale ? ' - current safety gates require review' : ''}</p>
        <p>Exact snapshot: <code>${agentEscape(draft.digest)}</code></p>
        <p>Résumé v${s.resume.version} - SHA-256 <code>${agentEscape(s.resume.sha256)}</code>
        <a href="${download}" target="_blank" rel="noopener">Review Word résumé</a>
        <a href="${comparison}" target="_blank" rel="noopener">Compare with master</a></p>
        ${draft.attempt ? `<p>Recorded ${agentEscape(draft.attempt.state)} (${agentEscape(draft.attempt.method)}) for revision ${agentEscape(draft.attempt.revision)} - snapshot <code>${agentEscape(draft.attempt.digest)}</code>${draft.attempt.receipt.confirmation_id ? ' - employer confirmation ' + agentEscape(draft.attempt.receipt.confirmation_id) : ''}</p>` : ''}
        ${s.questions_source ? `<p>Questions read from Greenhouse ${agentEscape(s.questions_source.fetched_at)} - schema digest <code>${agentEscape(s.questions_source.schema_digest)}</code></p>` : ''}
        ${draft.source_update ? `<div class="notice"><p>The employer's question set changed after this draft was reviewed. Review the newer set under "Fetch official application questions", then adopt it as a new revision. This invalidates any approval.</p>
          <label>Review attestation <textarea class="agent-refresh-attestation" rows="2"></textarea></label>
          <button type="button" class="button" data-agent-action="refresh_questions"${disabled}>Adopt the newer reviewed question set</button></div>` : ''}
        <ul>${(draft.blockers||[]).map(item=>'<li>'+agentEscape(item)+'</li>').join('')}</ul>
        <details><summary>Review candidate, template, job evidence and exact answers</summary>
        <pre>${agentEscape(JSON.stringify(s,null,2))}</pre></details>
        <p class="muted">To intentionally leave an optional question blank, answer it with {"declined":true,"evidence":"...","reviewed":true}. Required questions cannot be declined. Legal attestations remain unresolved and block approval even if reviewed.</p>
        <label>Answers (JSON with value, evidence, reviewed) <textarea class="agent-answers" rows="8" spellcheck="false">${agentEscape(JSON.stringify(s.answers,null,2))}</textarea></label>
        <button type="button" class="button" data-agent-action="edit"${disabled}>Save edits (invalidates approval)</button>
        ${reviewHtml(draft)}
        <label><input type="checkbox" class="agent-reviewed"> I reviewed this exact résumé, all answers and sensitive/legal questions</label>
        <label><input type="checkbox" class="agent-select"${disabled}> Include in bulk approval</label>
        <button type="button" class="button" data-agent-action="approve"${disabled}>Approve this snapshot</button>
        ${handoffHtml(draft)}
        <details><summary>Record actual manual submission confirmation</summary>
        <p>Only after submitting this exact résumé and answer snapshot yourself on the employer site.
        If the submitted content differs, do not confirm this snapshot.</p>
        ${earlierTargets(draft)}
        <label>Employer confirmation ID <input class="agent-confirmation-id"></label>
        <label>Employer receipt evidence <textarea class="agent-confirmation-evidence" rows="2"></textarea></label>
        <label><input type="checkbox" class="agent-confirmation-reviewed"> I verified the employer confirmation and exact submitted snapshot</label>
        <button type="button" class="button" data-agent-action="confirm_manual"${['confirmed','failed'].includes(draft.state)?' disabled':''}>Record verified manual confirmation</button></details>
      </article>`;
    }).join('') || '<p>No prepared applications. Candidate, template and posting gates must be resolved first.</p>';
    document.getElementById('application-agent-audit').textContent = JSON.stringify(agentState.audit,null,2);
    document.getElementById('application-agent-queue').querySelectorAll('[data-agent-action]').forEach(button => button.addEventListener('click', () => agentRun(async () => {
      const card = button.closest('[data-agent-id]');
      const draft = agentState.drafts.find(item => item.id === card.dataset.agentId);
      const name = button.dataset.agentAction;
      if (name === 'approve') {
        requireReviewed(card, draft);
        await agentRequest({action:'approve', selections:[approvalSelection(draft)]});
      } else if (name === 'edit') {
        await agentRequest({action:'edit', id:draft.id, digest:draft.digest, answers:JSON.parse(card.querySelector('.agent-answers').value)});
      } else if (name === 'refresh_questions') {
        await agentRequest({action:'refresh_questions', id:draft.id, digest:draft.digest, source_id:draft.source_update.id,
          source_digest:draft.source_update.digest, attestation:card.querySelector('.agent-refresh-attestation').value});
      } else if (name === 'handoff') {
        await agentRequest({action:'handoff', id:draft.id, digest:draft.digest});
      } else {
        if (!card.querySelector('.agent-confirmation-reviewed').checked) throw new Error('Review the employer receipt and exact submitted snapshot first.');
        const target = card.querySelector('.agent-confirm-target');
        const submitted = target ? target.value : draft.digest;
        await agentRequest({action:'confirm_manual', id:draft.id, digest:submitted,
          confirmation:{confirmation_id:card.querySelector('.agent-confirmation-id').value,
            evidence:card.querySelector('.agent-confirmation-evidence').value, submitted_digest:submitted, reviewed:true}});
      }
    })));
    document.getElementById('application-agent-queue').querySelectorAll('.agent-copy').forEach(button =>
      button.addEventListener('click', () => copyAnswer(button)));
  }
  function requireReviewed(card, draft) {
    if (!card.querySelector('.agent-reviewed').checked) throw new Error('Review the exact résumé and answers before approval.');
    if (draft.review && draft.review.requires_acknowledgement && !card.querySelector('.agent-review-ack').checked) {
      throw new Error('Review and acknowledge the headline, flagged claims, free-text answers and any pay check before approval.');
    }
    if (JSON.stringify(JSON.parse(card.querySelector('.agent-answers').value)) !== JSON.stringify(draft.snapshot.answers)) {
      throw new Error('Save answer edits before approving; unsaved changes are not approved.');
    }
  }
  document.getElementById('application-agent-refresh').addEventListener('click', () => agentRun(()=>agentRequest()));
  document.getElementById('application-agent-save-mode').addEventListener('click', () => agentRun(()=>agentRequest({action:'configure',mode:document.getElementById('application-agent-mode').value})));
  document.getElementById('application-agent-stop').addEventListener('click', () => agentRun(()=>agentRequest({action:'emergency_stop',enabled:true})));
  document.getElementById('application-agent-resume').addEventListener('click', () => agentRun(async()=> {
    if (!window.confirm('Clear the emergency stop? This does not approve or submit any application.')) return;
    await agentRequest({action:'emergency_stop',enabled:false});
  }));
  document.getElementById('application-agent-approve-selected').addEventListener('click', () => agentRun(async()=> {
    const selections = [...document.querySelectorAll('#application-agent-queue .agent-select:checked')].map(input => {
      const card = input.closest('[data-agent-id]');
      const draft = agentState.drafts.find(item=>item.id===card.dataset.agentId);
      requireReviewed(card,draft);
      return approvalSelection(draft);
    });
    if (!selections.length) throw new Error('Select reviewed snapshots first.');
    await agentRequest({action:'approve',selections});
  }));
  for (const [id,name] of [['candidate','verify_candidate'],['template','approve_template'],['posting','verify_posting'],['fetch','fetch_questions'],['prepare','prepare'],['rules','configure']]) {
    document.getElementById('application-agent-'+id).addEventListener('submit', event => {
      event.preventDefault();
      agentRun(async()=> {
        const form = event.target, data = {action:name};
        for (const field of ['job_key','track','attestation','evidence']) if (form.elements[field]) data[field] = form.elements[field].value;
        for (const field of ['facts','questions','policy']) if (form.elements[field]) data[field] = JSON.parse(form.elements[field].value);
        for (const field of ['available','not_applied']) if (form.elements[field]) data[field] = form.elements[field].checked;
        await agentRequest(data);
      });
    });
  }
}
"""
