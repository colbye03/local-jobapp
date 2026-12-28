"""Ranked queue of saved postings whose only open check is application history.

Presentation only. A row appears when the saved search says it would rank APPLY or MAYBE, its application history is
unknown or possible, and "history unverified" is its only blocker. The rows are provisional saved evidence, not eligibility.
Saved email is read to flag rows where a confirmation email names the job; that never changes history by itself.
The user records one row, or bulk-saves only the rows they ticked, and every row goes through the same server checks
(confirmed ledger, lifecycle records, possible matches, exact requisition). Possible matches are never cleared as
negative, nothing is selected in advance, and nothing here applies, emails or submits.
"""

import html
import re

import applied_jobs
import employer_registry
import job_fit
import job_product
import job_validation
import lifecycle_sync

LIMIT = 100
SHOWN_FIRST = 10
NOTE = "Confirmed not applied from the history review queue."
RECEIPT = re.compile(
    r"thank(?:s| you) for (?:applying|your (?:recent )?(?:job )?application|submitting your application)"
    r"|(?:we(?:'ve| have)? (?:successfully )?|successfully )received your (?:job )?application"
    r"|your (?:job )?application (?:has been |was )?(?:successfully )?(?:received|submitted|sent)"
    r"|application (?:received|submitted|confirmation)\b"
    r"|you(?:'ve| have)? (?:successfully )?applied\b", re.I)
UNFINISHED = re.compile(
    r"(?:complete|finish|resume) your (?:\w+ )?application|application (?:is )?incomplete|saved draft|\bjob alert",
    re.I)
EVIDENCE = {
    "named": "A saved confirmation email names this exact requisition.",
    "title": "A saved confirmation email names this job title at {company}. Check it is this requisition.",
    "possible": "{count} saved email(s) mention this job. Check them before answering.",
    "employer": "{count} application confirmation(s) from {company} do not name this role.",
}


def esc(value):
    return html.escape(str(value or ""), quote=True)


def receipts(jobs, candidates, entries):
    """What saved email says about each posting: exact-requisition receipt, title receipt, mention or nothing."""
    texts = []
    for item in candidates:
        text = " ".join(str(version.get(field, "")) for version in [item, *item.get("prior_match_evidence", [])]
                        for field in ("from", "subject", "snippet")).replace("\u2019", "'")
        receipt = bool(RECEIPT.search(text)) and not UNFINISHED.search(text)
        texts.append((item, f" {applied_jobs.normalized(text)} ", receipt))
    found = {}
    for job in jobs:
        key = applied_jobs.job_key(job.get("url", ""))
        names = [applied_jobs.normalized(name) for name in
                 applied_jobs.employer_names(job.get("company", ""), entries) if name]
        names = [name for name in names if len(name.replace(" ", "")) >= 4]
        related = [(item, receipt) for item, text, receipt in texts
                   if (key and key in item.get("job_keys", [])) or any(f" {name} " in text for name in names)]
        if not related:
            continue
        matched = applied_jobs.candidate_matches_with_aliases([item for item, _ in related], job, entries)
        confirmed = [item for item, receipt in related if receipt and item in matched]
        exact = [item for item in confirmed if (key and key in item.get("job_keys", [])) or any(
            applied_jobs.possible_requisition_match(item, {**job, "company": name})
            for name in applied_jobs.employer_names(job.get("company", ""), entries) if name)]
        if exact:
            found[job["job_key"]] = ("named", len(exact))
        elif confirmed:
            found[job["job_key"]] = ("title", len(confirmed))
        elif matched:
            found[job["job_key"]] = ("possible", len(matched))
        elif count := sum(receipt for _, receipt in related):
            found[job["job_key"]] = ("employer", count)
    return found


def page_receipts(jobs):
    """Email evidence for the queued rows; the page still works when the local store cannot be read."""
    try:
        candidates = applied_jobs.read_json(applied_jobs.CANDIDATES, {"candidates": []}).get("candidates", [])
        return receipts(queue(jobs)[:LIMIT], candidates, employer_registry.load(problems=[]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def queue(jobs):
    """Reviewable saved rows, ranked: provisional APPLY first, then fit score, then the saved order."""
    ranked = []
    for position, job in enumerate(jobs):
        fit = job.get("fit")
        if not isinstance(fit, dict) or fit.get("recommendation") != "NEEDS VERIFICATION":
            continue
        provisional = fit.get("provisional")
        blockers = fit.get("blockers")
        if (provisional not in ("APPLY", "MAYBE") or job.get("application_status") not in ("unknown", "possible")
                or not isinstance(blockers, list)
                or {item.get("code") for item in blockers if isinstance(item, dict)} != {"history_unverified"}):
            continue
        if (job.get("result_visibility", "active") != "active" or job.get("result_in_latest") is False
                or job.get("validation", {}).get("exclusion")):
            continue
        url, key = job.get("url"), job.get("job_key")
        if not isinstance(url, str) or not isinstance(key, str) or not applied_jobs.is_key_for(url, key):
            continue
        total = fit.get("total")
        ranked.append(((provisional != "APPLY", -(total if isinstance(total, int) else -1), position), job))
    ranked.sort(key=lambda item: item[0])
    return [job for _, job in ranked]


def evidence(key, latest, database, reviews_path):
    """Read bounded excerpts for a saved exact requisition; never change history or contact Gmail."""
    import json

    with latest.open(encoding="utf-8") as stream:
        report = json.load(stream)
    job = next((row for row in report["jobs"] if row.get("job_key") == key), None)
    if job is None:
        raise LookupError("That job is no longer in the latest saved search.")
    if not isinstance(key, str) or not applied_jobs.is_key_for(job.get("url", ""), key):
        raise ValueError("Evidence requires a recognized exact employer requisition.")
    problems = []
    entries = employer_registry.load(problems=problems)
    ledger = job_product.ledger_with_lifecycle(
        applied_jobs.read_json(applied_jobs.LEDGER, {"confirmed": []}), database)
    reviews = applied_jobs.read_json(reviews_path, {})
    candidates = applied_jobs.read_json(applied_jobs.CANDIDATES, {"candidates": []})
    confirmed = applied_jobs.is_recorded(job, applied_jobs.recorded_keys(ledger)) \
        or applied_jobs.review_confirms_application(reviews.get(key))
    matches = applied_jobs.candidate_matches_with_aliases(candidates.get("candidates", []), job, entries)
    roles = applied_jobs.matching_role_evidence_with_aliases(job, ledger.get("role_evidence", []), entries)
    return {
        "confirmed": confirmed,
        "candidate_store_available": applied_jobs.CANDIDATES.exists(),
        "ledger_available": applied_jobs.LEDGER.exists(),
        "lifecycle_available": lifecycle_sync.database_path(database).exists(),
        "alias_warnings": bool(problems),
        "match_count": len(matches),
        "matches": [{"message_id": str(item.get("message_id", ""))[:200],
                     "date": str(item.get("date", ""))[:200],
                     "from": str(item.get("from", ""))[:300],
                     "subject": str(item.get("subject", ""))[:500],
                     "snippet": str(item.get("snippet", ""))[:500],
                     "exact_link": key in item.get("job_keys", []),
                     "requisition_match": any(applied_jobs.possible_requisition_match(
                         item, {**job, "company": name})
                         for name in applied_jobs.employer_names(job["company"], entries) if name),
                     "incomplete_body": bool(item.get("incomplete_body")),
                     "prior_count": len(item.get("prior_match_evidence", [])),
                     "prior": [{"from": str(version.get("from", ""))[:300],
                                "subject": str(version.get("subject", ""))[:500],
                                "snippet": str(version.get("snippet", ""))[:500]}
                               for version in item.get("prior_match_evidence", [])[:3]]}
                    for item in matches[:10]],
        "role_count": len(roles),
        "roles": [{"date": str(item.get("applied_date", ""))[:200],
                   "message_id": str(item.get("evidence_message_id", ""))[:200]} for item in roles[:10]],
        "coverage_incomplete": bool(candidates.get("truncated_queries")
                                    or candidates.get("messages_with_skipped_parts")),
    }


def row(rank, job, safe_url, hidden, receipt=None):
    fit, key = job["fit"], job["job_key"]
    pay = job.get("validation", {}).get("pay", {})
    pay_label = job_validation.pay_band(pay) or "Base unverified"
    version = fit.get("engine_version")
    stale = (f'<span class="history-stale">Scored by {esc(version)}; current engine is {esc(job_fit.ENGINE_VERSION)}. '
             f'Rescreen with the next search.</span>' if version != job_fit.ENGINE_VERSION else "")
    url = safe_url(job["url"])
    link = (f'<a class="button" href="{esc(url)}" target="_blank" rel="noopener noreferrer">Open posting</a>'
            if url else "")
    total = fit.get("total")
    level, count = receipt or ("", 0)
    matched = ' data-matched="true"' if level in {"named", "title", "possible"} else ""
    email = (f'<p class="history-receipt history-receipt-{level}">'
             f'{esc(EVIDENCE[level].format(company=job.get("company"), count=count))}</p>' if level else "")
    return (
        f'<li class="history-row" data-history-key="{esc(key)}" data-provisional="{esc(fit["provisional"])}"'
        f' data-receipt="{level}"{matched} data-title="{esc(job.get("title"))} — {esc(job.get("company"))}"'
        f'{" hidden" if hidden else ""}>'
        f'<div class="history-main"><span class="history-rank" aria-hidden="true">{rank}</span>'
        f'<div class="history-title"><strong>{esc(job.get("title"))}</strong>'
        f'<small>{esc(job.get("company"))} · {esc(job.get("location"))} · {esc(pay_label)}</small></div>'
        f'<div class="history-fit"><span class="history-badge">Provisional {esc(fit["provisional"])}</span>'
        f'<small>{"Fit " + esc(total) + "/100" if isinstance(total, int) else "Fit not scored"}</small></div></div>'
        f'<p class="history-evidence">Saved evidence from {esc(str(job.get("screened_at") or "")[:10] or "an earlier search")}'
        f' · requisition {esc(key)} {stale}</p>{email}'
        f'<div class="history-actions">{link}'
        f'<label class="history-select-label"><input type="checkbox" class="history-select"> Select for bulk save</label>'
        f'<button type="button" class="button history-evidence-load">Check saved evidence</button>'
        f'<div class="history-evidence-result" role="status"></div>'
        f'<label><input type="checkbox" class="history-check"> I checked my own application history for this exact '
        f'requisition and I have not applied.</label>'
        f'<button type="button" class="button history-confirm" disabled>Confirm not applied</button>'
        f'<label><input type="checkbox" class="history-applied-check"> I verified that I applied for this exact requisition.</label>'
        f'<button type="button" class="button history-applied" disabled>Record applied</button></div>'
        f'<p class="history-status" role="status"></p></li>'
    )


def section(jobs, safe_url, saved_label="", receipts=None):
    rows = queue(jobs)
    if not rows:
        return ""
    shown = rows[:LIMIT]
    receipts = receipts or {}
    apply_count = sum(job["fit"]["provisional"] == "APPLY" for job in rows)
    named = sum((receipts.get(job["job_key"]) or ("",))[0] == "named" for job in shown)
    more = len(shown) - SHOWN_FIRST
    bulk = (
        '<div class="history-bulk"><span id="history-selected" role="status">0 selected</span>'
        + (f'<button type="button" class="button" id="history-pick">Tick the {named} with a confirmation email</button>'
           if named else "")
        + '<button type="button" class="button" id="history-bulk-applied" disabled>Record ticked as applied</button>'
        '<button type="button" class="button" id="history-bulk-not" disabled>Record ticked as not applied</button>'
        '<button type="button" class="button quiet" id="history-undo" hidden>Undo not-applied saves</button></div>'
        '<div class="history-confirm-box" id="history-bulk-box" hidden><p></p><ul></ul>'
        '<button type="button" class="button primary" id="history-bulk-yes">Yes, save these</button> '
        '<button type="button" class="button quiet" id="history-bulk-cancel">Cancel</button></div>'
    )
    items = "".join(row(i, job, safe_url, i > SHOWN_FIRST, receipts.get(job["job_key"]))
                    for i, job in enumerate(shown, 1))
    return (
        '<details id="history-review" class="panel history-review"><summary>'
        f'Confirm application history · {len(rows)} to review '
        f'<small>({apply_count} provisional APPLY · {len(rows) - apply_count} provisional MAYBE)</small></summary>'
        '<p><strong>Provisional, from saved evidence.</strong> Each posting below would rank APPLY or MAYBE if its '
        'application history were verified, and that is its only open check. The ranking comes from the saved search'
        f'{" of " + esc(saved_label) if saved_label else ""} and may be out of date. It is not eligibility and not a '
        'recommendation to apply yet.</p>'
        '<p>Confirm a posting only after you checked your own email, employer portals and records for that exact '
        'requisition. Save one row, or tick several and review the list before saving them together. Northstar still '
        'checks each one against its ledger and lifecycle records and refuses the change when it finds a confirmed or '
        'possible earlier application. Check saved evidence reads local records only; a match is not proof and absent '
        'evidence does not mean you did not apply. Record applied only after verifying the exact requisition. Nothing is '
        'applied, emailed or submitted.</p>'
        f'{bulk}<ol class="history-list">{items}</ol>'
        + (f'<p><button type="button" class="button" id="history-more">Show {more} more</button></p>' if more > 0 else '')
        + (f'<p class="muted">Showing the top {LIMIT} of {len(rows)}.</p>' if len(rows) > LIMIT else '')
        + '<p id="history-summary" role="status"></p>'
        '<p id="history-reload-row" hidden><button type="button" class="button primary" id="history-reload">'
        'Reload to update the recommendations</button></p></details>'
    )


STYLE = """
.history-review>summary small{display:block;font-weight:500;color:var(--muted);margin-top:2px}
.history-list{list-style:none;margin:14px 0 0;padding:0;display:grid;gap:12px}
.history-row{border:1px solid var(--line);border-radius:12px;background:var(--surface-2);padding:14px}
.history-row[hidden]{display:none}
.history-row[data-done="true"]{opacity:.7}
.history-main{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:12px;align-items:start}
.history-rank{display:inline-grid;place-items:center;min-width:28px;height:28px;border-radius:14px;background:var(--surface-3);font-weight:700;font-size:.85rem}
.history-title{min-width:0;overflow-wrap:anywhere}
.history-title small,.history-fit small{display:block;color:var(--muted);margin-top:2px}
.history-fit{text-align:right}
.history-badge{display:inline-block;padding:2px 10px;border-radius:999px;border:1px solid var(--warning);background:var(--warning-bg);color:var(--warning);font-size:.78rem;font-weight:700;white-space:nowrap}
.history-evidence{margin:8px 0 0;color:var(--muted);font-size:.86rem;overflow-wrap:anywhere}
.history-stale{display:block;color:var(--warning);margin-top:2px}
.history-actions{display:flex;flex-wrap:wrap;gap:10px 14px;align-items:center;margin-top:10px}
.history-actions label{flex:1 1 260px;display:flex;gap:10px;align-items:flex-start}
.history-actions input{margin-top:3px}
.history-evidence-result{flex-basis:100%;white-space:pre-wrap;overflow-wrap:anywhere}
.history-status{margin:0;min-height:0;overflow-wrap:anywhere}
.history-status:not(:empty){margin-top:10px}
.history-receipt{margin:8px 0 0;font-size:.86rem;overflow-wrap:anywhere}
.history-receipt-named,.history-receipt-title,.history-receipt-possible{color:var(--warning);font-weight:600}
.history-receipt-employer{color:var(--muted)}
.history-bulk{display:flex;flex-wrap:wrap;gap:10px 14px;align-items:center;margin-top:12px}
.history-confirm-box{border:1px solid var(--warning);border-radius:12px;padding:12px;margin-top:10px;overflow-wrap:anywhere}
.history-confirm-box[hidden]{display:none}
@media (max-width:850px){
  .history-main{grid-template-columns:auto minmax(0,1fr)}
  .history-fit{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;text-align:left}
  .history-fit small{margin:0}
  .history-actions{display:grid;grid-template-columns:minmax(0,1fr)}
  .history-actions .button,.history-actions>a{width:100%;text-align:center;justify-content:center}
  .history-actions label{flex:none}
  .history-actions .history-select-label{min-height:44px;align-items:center}
  .history-bulk,.history-confirm-box{display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
  .history-confirm-box[hidden]{display:none}
  .history-bulk .button,.history-confirm-box .button{width:100%;justify-content:center;min-height:44px}
}
"""

SCRIPT = """
(function(){
  const panel=document.getElementById('history-review');
  if(!panel)return;
  const summary=document.getElementById('history-summary'), reloadRow=document.getElementById('history-reload-row');
  const more=document.getElementById('history-more');
  let saved=0;
  if(more)more.addEventListener('click',()=>{
    panel.querySelectorAll('.history-row[hidden]').forEach(row=>{row.hidden=false;});
    more.parentElement.hidden=true;
  });
  document.getElementById('history-reload').addEventListener('click',()=>{location.hash='jobs';location.reload();});
  const counter=document.getElementById('history-selected'), pick=document.getElementById('history-pick'),
    bulkApplied=document.getElementById('history-bulk-applied'), bulkNot=document.getElementById('history-bulk-not'),
    undo=document.getElementById('history-undo'), confirmBox=document.getElementById('history-bulk-box'),
    yes=document.getElementById('history-bulk-yes');
  let pending=null;
  const undoable=new Set();
  const ticked=()=>[...panel.querySelectorAll('.history-select:checked')].map(input=>input.closest('.history-row'));
  function refresh(){
    const count=ticked().length;
    counter.textContent=count+' selected';
    bulkApplied.disabled=bulkNot.disabled=!count;
    confirmBox.hidden=true;pending=null;
  }
  function finish(row,positive,message){
    row.dataset.done='true';
    row.querySelectorAll('input, button').forEach(control=>{control.disabled=true;if(control.type==='checkbox')control.checked=false;});
    const out=row.querySelector('.history-status');
    out.textContent=message;out.className='history-status success';
    if(!positive){undoable.add(row.dataset.historyKey);undo.hidden=false;}
    saved+=1;
    summary.textContent=saved+(saved===1?' confirmation':' confirmations')+' saved in this session.';
    reloadRow.hidden=false;
  }
  if(pick)pick.addEventListener('click',()=>{
    panel.querySelectorAll('.history-row[data-receipt="named"]:not([data-done])').forEach(row=>{
      row.hidden=false;row.querySelector('.history-select').checked=true;});
    refresh();
  });
  function propose(action){
    let rows=ticked();
    const skipped=action==='not_applied'?rows.filter(row=>row.dataset.matched):[];
    rows=rows.filter(row=>!skipped.includes(row));
    let text=action==='applied'?
      'You are confirming that you applied for each of these exact requisitions. This cannot be undone here.':
      'You are confirming that you checked your own records and have not applied for any of these exact requisitions.';
    if(skipped.length)text+=' '+skipped.length+' ticked row(s) with saved email matches are left out; review them one at a time.';
    confirmBox.querySelector('p').textContent=text;
    confirmBox.querySelector('ul').replaceChildren(...rows.map(row=>{
      const item=document.createElement('li');item.textContent=row.dataset.title;return item;}));
    pending={action,rows};yes.disabled=!rows.length;confirmBox.hidden=false;
  }
  bulkApplied.addEventListener('click',()=>propose('applied'));
  bulkNot.addEventListener('click',()=>propose('not_applied'));
  document.getElementById('history-bulk-cancel').addEventListener('click',()=>{confirmBox.hidden=true;pending=null;});
  yes.addEventListener('click',async()=>{
    if(!pending)return;
    const {action,rows}=pending;pending=null;yes.disabled=true;
    try{
      const d=await postJSON('/api/history-bulk',{action,job_keys:rows.map(row=>row.dataset.historyKey)});
      d.results.forEach(result=>{
        const row=rows.find(item=>item.dataset.historyKey===result.job_key);
        if(!row)return;
        if(result.saved){finish(row,action==='applied','Saved. '+result.message);return;}
        const out=row.querySelector('.history-status');
        out.textContent='Not saved: '+result.message;out.className='history-status error';
        row.querySelector('.history-select').checked=false;
      });
      refresh();
      counter.textContent=d.results.filter(item=>item.saved).length+' of '+d.results.length+' saved.';
    }catch(error){counter.textContent='Not saved: '+error.message;confirmBox.hidden=true;}
  });
  undo.addEventListener('click',async()=>{
    undo.disabled=true;
    try{
      const d=await postJSON('/api/history-bulk',{action:'reset_history',job_keys:[...undoable]});
      d.results.filter(result=>result.saved).forEach(result=>{
        const row=[...panel.querySelectorAll('.history-row')].find(item=>item.dataset.historyKey===result.job_key);
        undoable.delete(result.job_key);saved-=1;
        if(!row)return;
        delete row.dataset.done;
        row.querySelectorAll('input, button').forEach(control=>{control.disabled=false;});
        row.querySelectorAll('.history-confirm, .history-applied').forEach(button=>{button.disabled=true;});
        const out=row.querySelector('.history-status');
        out.textContent='Undone: your application history for this job is unknown again.';out.className='history-status';
      });
      undo.hidden=!undoable.size;
      summary.textContent=saved+(saved===1?' confirmation':' confirmations')+' saved in this session.';
    }catch(error){counter.textContent='Undo failed: '+error.message;}
    undo.disabled=false;
  });
  panel.addEventListener('change',event=>{
    if(event.target.closest('.history-select')){refresh();return;}
    const box=event.target.closest('.history-check');
    if(box)box.closest('.history-row').querySelector('.history-confirm').disabled=!box.checked;
    const applied=event.target.closest('.history-applied-check');
    if(applied)applied.closest('.history-row').querySelector('.history-applied').disabled=!applied.checked;
  });
  panel.addEventListener('click',async event=>{
    const load=event.target.closest('.history-evidence-load');
    if(load){
      const row=load.closest('.history-row'), out=row.querySelector('.history-evidence-result');
      load.disabled=true;out.textContent='Checking saved evidence…';
      try{
        const d=await postJSON('/api/history-evidence',{job_key:row.dataset.historyKey});
        const lines=[d.confirmed?'Confirmed application exists in local history.':'No confirmed exact application found in the records checked.',
          'Email matches: '+d.match_count+'; role-level records: '+d.role_count+'. Matches require manual verification.'];
        if(!d.candidate_store_available||!d.ledger_available||!d.lifecycle_available||d.coverage_incomplete||d.alias_warnings)
          lines.push('Some local evidence or coverage is unavailable or incomplete; history remains unresolved.');
        d.matches.forEach(m=>{
          lines.push((m.exact_link?'Exact posting link':m.requisition_match?'Possible requisition ID and employer match':'Possible title and employer match')+
            (m.incomplete_body?' (body incomplete)':'')+'\\n'+[m.date,m.from,m.subject,m.snippet,'Message ID: '+m.message_id].filter(Boolean).join(' · '));
          m.prior.forEach(p=>lines.push('Earlier saved message metadata: '+[p.from,p.subject,p.snippet].filter(Boolean).join(' · ')));
          if(m.prior_count>3)lines.push('Only the first 3 earlier metadata versions are shown.');
        });
        d.roles.forEach(r=>lines.push('Role-level record (requisition unverified): '+r.date+' · Message ID: '+r.message_id));
        if(d.match_count>10||d.role_count>10)lines.push('Only the first 10 matches of each type are shown.');
        lines.push('Missing evidence is not evidence that you did not apply.');
        out.textContent=lines.join('\\n\\n');
      }catch(error){out.textContent='Evidence unavailable: '+error.message;}
      load.disabled=false;return;
    }
    const button=event.target.closest('.history-confirm, .history-applied');
    if(!button||button.disabled)return;
    const row=button.closest('.history-row'), positive=button.classList.contains('history-applied'),
      box=row.querySelector(positive?'.history-applied-check':'.history-check'), out=row.querySelector('.history-status');
    if(!box.checked)return;
    button.disabled=true;box.disabled=true;out.textContent='Saving…';out.className='history-status';
    try{
      const d=await postJSON('/api/review',{job_key:row.dataset.historyKey,action:positive?'applied':'not_applied',
        note:positive?'Confirmed applied from the history review queue.':%(note)s});
      finish(row,positive,positive?'Saved: you confirmed you applied for this requisition. '+d.message+' Reload to update recommendations.':
        'Saved: you confirmed you have not applied. The saved recommendation updates after you reload.');
    }catch(error){
      out.textContent='Not saved: '+error.message;out.className='history-status error';
      box.disabled=false;box.checked=false;
    }
  });
})();
""" % {"note": '"' + NOTE + '"'}
