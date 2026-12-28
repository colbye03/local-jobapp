"""Ranked queue of saved postings whose only open check is application history.

Presentation only. A row appears when the saved search says it would rank APPLY or MAYBE, its application history is
unknown or possible, and "history unverified" is its only blocker. The rows are provisional saved evidence, not eligibility.
Each confirmation is an explicit individual statement sent to the existing /api/review action, which keeps its own
server-side checks (confirmed ledger, lifecycle records, possible matches, exact requisition). Possible matches are
never cleared as negative. Nothing here confirms in bulk, applies, emails or submits.
"""

import html

import applied_jobs
import employer_registry
import job_fit
import job_product
import job_validation
import lifecycle_sync

LIMIT = 100
SHOWN_FIRST = 10
NOTE = "Confirmed not applied from the history review queue."


def esc(value):
    return html.escape(str(value or ""), quote=True)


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


def row(rank, job, safe_url, hidden):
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
    return (
        f'<li class="history-row" data-history-key="{esc(key)}" data-provisional="{esc(fit["provisional"])}"'
        f'{" hidden" if hidden else ""}>'
        f'<div class="history-main"><span class="history-rank" aria-hidden="true">{rank}</span>'
        f'<div class="history-title"><strong>{esc(job.get("title"))}</strong>'
        f'<small>{esc(job.get("company"))} · {esc(job.get("location"))} · {esc(pay_label)}</small></div>'
        f'<div class="history-fit"><span class="history-badge">Provisional {esc(fit["provisional"])}</span>'
        f'<small>{"Fit " + esc(total) + "/100" if isinstance(total, int) else "Fit not scored"}</small></div></div>'
        f'<p class="history-evidence">Saved evidence from {esc(str(job.get("screened_at") or "")[:10] or "an earlier search")}'
        f' · requisition {esc(key)} {stale}</p>'
        f'<div class="history-actions">{link}'
        f'<button type="button" class="button history-evidence-load">Check saved evidence</button>'
        f'<div class="history-evidence-result" role="status"></div>'
        f'<label><input type="checkbox" class="history-check"> I checked my own application history for this exact '
        f'requisition and I have not applied.</label>'
        f'<button type="button" class="button history-confirm" disabled>Confirm not applied</button>'
        f'<label><input type="checkbox" class="history-applied-check"> I verified that I applied for this exact requisition.</label>'
        f'<button type="button" class="button history-applied" disabled>Record applied</button></div>'
        f'<p class="history-status" role="status"></p></li>'
    )


def section(jobs, safe_url, saved_label=""):
    rows = queue(jobs)
    if not rows:
        return ""
    shown = rows[:LIMIT]
    apply_count = sum(job["fit"]["provisional"] == "APPLY" for job in rows)
    more = len(shown) - SHOWN_FIRST
    return (
        '<details id="history-review" class="panel history-review"><summary>'
        f'Confirm application history · {len(rows)} to review '
        f'<small>({apply_count} provisional APPLY · {len(rows) - apply_count} provisional MAYBE)</small></summary>'
        '<p><strong>Provisional, from saved evidence.</strong> Each posting below would rank APPLY or MAYBE if its '
        'application history were verified, and that is its only open check. The ranking comes from the saved search'
        f'{" of " + esc(saved_label) if saved_label else ""} and may be out of date. It is not eligibility and not a '
        'recommendation to apply yet.</p>'
        '<p>Confirm a posting only after you checked your own email, employer portals and records for that exact '
        'requisition. Each confirmation is saved individually. Northstar still checks its own ledger and lifecycle '
        'records and refuses the change when it finds a confirmed or possible earlier application. Check saved evidence '
        'reads local records only; a match is not proof and absent evidence does not mean you did not apply. '
        'Record applied only after verifying the exact requisition. Nothing is '
        'applied, emailed or submitted.</p>'
        f'<ol class="history-list">{"".join(row(i, job, safe_url, i > SHOWN_FIRST) for i, job in enumerate(shown, 1))}</ol>'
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
@media (max-width:850px){
  .history-main{grid-template-columns:auto minmax(0,1fr)}
  .history-fit{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;text-align:left}
  .history-fit small{margin:0}
  .history-actions{display:grid;grid-template-columns:minmax(0,1fr)}
  .history-actions .button,.history-actions>a{width:100%;text-align:center;justify-content:center}
  .history-actions label{flex:none}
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
  panel.addEventListener('change',event=>{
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
      row.dataset.done='true';
      row.querySelectorAll('input, button').forEach(control=>{control.disabled=true;});
      out.textContent=positive?'Saved: you confirmed you applied for this requisition. '+d.message+' Reload to update recommendations.':
        'Saved: you confirmed you have not applied. The saved recommendation updates after you reload.';
      out.className='history-status success';
      saved+=1;
      summary.textContent=saved+(saved===1?' confirmation':' confirmations')+' saved in this session.';
      reloadRow.hidden=false;
    }catch(error){
      out.textContent='Not saved: '+error.message;out.className='history-status error';
      box.disabled=false;box.checked=false;
    }
  });
})();
""" % {"note": '"' + NOTE + '"'}
