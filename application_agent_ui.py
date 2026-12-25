"""Application-agent HTTP contract and progressively enhanced, local review panel.

All job and file paths come from trusted server state, never the request. This
module makes no network calls and does not install submission adapters.
"""

import copy
import json
from pathlib import Path

import application_agent as agent
import candidate_profile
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
"""
ACTION_FIELDS = {
    "configure": {"mode", "policy"}, "emergency_stop": {"enabled"},
    "verify_candidate": {"facts", "attestation"}, "approve_template": {"track", "attestation"},
    "verify_posting": {"job_key", "available", "not_applied", "evidence"},
    "prepare": {"job_key", "questions", "track", "attestation"},
    "edit": {"id", "digest", "answers"}, "approve": {"selections"},
    "confirm_manual": {"id", "digest", "confirmation"}, "submit": {"id", "digest"},
}
CAPABILITIES = {
    "preparation": True, "manual_confirmation": True,
    "authorized_transports": [], "real_submission": False,
    "form_completion": "Local verified-answer preparation only; no live employer form filling.",
    "autonomous_submission": False,
    "limitation": "No real employer submission integration is installed. Use manual preparation. "
                  "CAPTCHA, sign-in and restricted methods must be completed by the user on the employer site.",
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
        if result.get("application_status") != "confirmed":
            result["application_status"] = "user_not_applied"
    # Preserve the repository's active screening policy, including Phase 2 refinements.
    result["validation"] = job_validation.screen(result, result.get("user_review"))
    result["fit"] = job_fit.evaluate(result, profile, job_fit.cached_corpus(directory),
                                     result.get("application_status"))
    return result


def payload(db=None, *, latest=None, directory=None, profile_path=None, result_report=None, confirmed_keys=()):
    directory = Path(directory or resume_engine.RESUME_DIRECTORY)
    drafts = agent.queue(db)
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
    return {"settings": agent.settings(db), "capabilities": CAPABILITIES, "drafts": drafts,
            "report_available": report_available,
            "candidate_verified": bool(candidate),
            "approved_tracks": [track for track, entry in templates.items() if entry],
            "audit": agent.history(db)}


def action(data, latest, db=None, *, directory=None, profile_path=None, confirmed_keys=(), result_report=None):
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
    elif name in ("verify_posting", "prepare", "approve", "submit"):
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
            if name == "submit":
                key = agent.get_draft(db, data.get("id"))["job_key"]
            if key not in jobs:
                raise agent.AgentError("Select a posting from the current saved report.")
            if key in set(confirmed_keys):
                raise agent.AgentError("This requisition is confirmed in the application ledger.")
            if name in ("prepare", "submit") and (jobs[key].get("result_visibility", "active") != "active"
                                                  or jobs[key].get("result_in_latest", True) is not True):
                raise agent.AgentError("Prepare/dispatch only active results from the current report; restore first.")
            if name == "verify_posting":
                verify_posting(db, jobs[key], data)
            else:
                job = current_job(db, jobs[key], profile, directory)
                if name == "prepare":
                    agent.prepare(db, job, profile, data.get("questions"), directory=directory,
                                  track=data.get("track"), questions_attestation=data.get("attestation"))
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
Derived masters are not approved. Real submission integrations are unavailable.
Complete CAPTCHA, sign-in and restricted forms yourself on the employer site.</div>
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
<details><summary>Prepare a saved posting</summary>
<form id="application-agent-posting"><label>Saved job key <input name="job_key" required maxlength="300"></label>
<label>Employer availability and history evidence <textarea name="evidence" required rows="2"></textarea></label>
<label><input type="checkbox" name="available" required> I checked that the employer still accepts this posting</label>
<label><input type="checkbox" name="not_applied" required> I checked my complete history and have not applied</label>
<button class="button" type="submit">Record posting/history verification</button></form>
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
  function renderAgent() {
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
        <ul>${(draft.blockers||[]).map(item=>'<li>'+agentEscape(item)+'</li>').join('')}</ul>
        <details><summary>Review candidate, template, job evidence and exact answers</summary>
        <pre>${agentEscape(JSON.stringify(s,null,2))}</pre></details>
        <label>Answers (JSON with value, evidence, reviewed) <textarea class="agent-answers" rows="8" spellcheck="false">${agentEscape(JSON.stringify(s.answers,null,2))}</textarea></label>
        <button type="button" class="button" data-agent-action="edit"${disabled}>Save edits (invalidates approval)</button>
        <label><input type="checkbox" class="agent-reviewed"> I reviewed this exact résumé, all answers and sensitive/legal questions</label>
        <label><input type="checkbox" class="agent-select"${disabled}> Include in bulk approval</label>
        <button type="button" class="button" data-agent-action="approve"${disabled}>Approve this snapshot</button>
        <details><summary>Record actual manual submission confirmation</summary>
        <p>Only after submitting this exact résumé and answer snapshot yourself on the employer site.
        If the submitted content differs, do not confirm this snapshot.</p>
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
        await agentRequest({action:'approve', selections:[{id:draft.id,digest:draft.digest}]});
      } else if (name === 'edit') {
        await agentRequest({action:'edit', id:draft.id, digest:draft.digest, answers:JSON.parse(card.querySelector('.agent-answers').value)});
      } else {
        if (!card.querySelector('.agent-confirmation-reviewed').checked) throw new Error('Review the employer receipt and exact submitted snapshot first.');
        await agentRequest({action:'confirm_manual', id:draft.id, digest:draft.digest,
          confirmation:{confirmation_id:card.querySelector('.agent-confirmation-id').value,
            evidence:card.querySelector('.agent-confirmation-evidence').value, submitted_digest:draft.digest, reviewed:true}});
      }
    })));
  }
  function requireReviewed(card, draft) {
    if (!card.querySelector('.agent-reviewed').checked) throw new Error('Review the exact résumé and answers before approval.');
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
      return {id:draft.id,digest:draft.digest};
    });
    if (!selections.length) throw new Error('Select reviewed snapshots first.');
    await agentRequest({action:'approve',selections});
  }));
  for (const [id,name] of [['candidate','verify_candidate'],['template','approve_template'],['posting','verify_posting'],['prepare','prepare'],['rules','configure']]) {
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
