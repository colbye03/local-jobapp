"""Blind labelling of the held-out accuracy sample in the dashboard.

Northstar's own verdict, fit score and sampling stratum are never shown, so the labels stay independent. Labels go to
eval/labels.csv (the same file eval_labels.py scores) and every change is appended to eval/label-history.jsonl.
"""

import csv
import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit

import eval_labels

REASONS = ("location", "clearance", "travel", "pay", "role", "level", "other")
_LOCK = threading.Lock()

STYLE = """
:root{color-scheme:dark;--page:#0c111b;--surface:#141e2b;--line:#2b394b;--ink:#f0f4f8;--muted:#a4b2c3;
--accent:#70e3c4;--accent-ink:#082920;--warning:#f6c777;--negative:#f1a4a7}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:15px/1.6 "Segoe UI",system-ui,sans-serif}
main{max-width:860px;margin:0 auto;padding:18px 16px 170px}a{color:var(--accent)}p{margin:8px 0}.muted{color:var(--muted)}
h1{font-size:1.5rem;line-height:1.25;margin:10px 0 4px}
.card{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px;margin:14px 0}
.description{white-space:pre-wrap;overflow-wrap:anywhere}
.decide{position:fixed;left:0;right:0;bottom:0;background:var(--surface);border-top:1px solid var(--line);
padding:10px 16px calc(10px + env(safe-area-inset-bottom))}
.decide>div{max-width:860px;margin:0 auto;display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.decide span:empty{display:none}
button,select,input{font:inherit;border-radius:8px;border:1px solid var(--line);background:var(--page);color:var(--ink);
min-height:44px;padding:8px 14px}
button{cursor:pointer;font-weight:600}button.apply{border-color:var(--accent);color:var(--accent)}
button.maybe{border-color:var(--warning);color:var(--warning)}button.skip{border-color:var(--negative);color:var(--negative)}
button[aria-pressed="true"]{outline:3px solid var(--ink)}input{flex:1;min-width:120px;width:0}
:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
progress{width:100%;height:8px;accent-color:var(--accent)}
"""

SCRIPT = """
(()=>{
const form=document.getElementById('label-form'); if(!form) return;
const status=document.getElementById('label-status');
async function save(label){
  const body={job_key:form.dataset.key,label,reason:document.getElementById('reason').value,
    notes:document.getElementById('notes').value};
  if(label==='SKIP'&&!body.reason){status.textContent='Choose why this is a SKIP first.';
    document.getElementById('reason').focus();return;}
  status.textContent='Saving…';
  try{
    const response=await fetch('/api/label',{method:'POST',headers:{'Content-Type':'application/json',
      'X-CSRF-Token':form.dataset.token},body:JSON.stringify(body)});
    const result=await response.json();
    if(!response.ok){status.textContent=result.error||'Not saved.';return;}
    location.assign('/label');
  }catch{status.textContent='Not saved: the dashboard did not answer.';}
}
document.querySelectorAll('button[data-label]').forEach(button=>
  button.addEventListener('click',()=>save(button.dataset.label)));
form.addEventListener('submit',event=>event.preventDefault());
document.addEventListener('keydown',event=>{
  if(event.target.matches('input,select,textarea')||event.ctrlKey||event.metaKey||event.altKey) return;
  const label={a:'APPLY',m:'MAYBE',s:'SKIP'}[event.key.toLowerCase()];
  if(label){event.preventDefault();save(label);}
});
})();
"""


def _rows(folder):
    with open(Path(folder) / "labels.csv", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        return reader.fieldnames, list(reader)


def _jobs(folder):
    sample = json.loads((Path(folder) / "sample.json").read_text(encoding="utf-8"))["sample"]
    return {entry["job"]["job_key"]: entry["job"] for entry in sample}


def _labelled(row):
    return bool((row.get("label") or "").strip())


def progress(folder):
    """``(labelled, total)`` for the current sheet, or ``None`` when no sample has been drawn."""
    try:
        _, rows = _rows(folder)
    except OSError:
        return None
    return sum(map(_labelled, rows)), len(rows)


def nav_link(folder):
    counts = progress(folder)
    if not counts:
        return ""
    return (f'<a href="/label"><span class="nav-icon" aria-hidden="true">✓</span>Accuracy labels'
            f'<span class="nav-count">{counts[1] - counts[0]}</span></a>')


def save(folder, job_key, label, reason="", notes=""):
    """Write one label into the sheet (keeping every other column) and record the change."""
    label = str(label or "").strip().upper()
    reason = str(reason or "").strip().lower()
    if label not in eval_labels.LABELS:
        raise ValueError("Choose APPLY, MAYBE or SKIP.")
    if reason and reason not in REASONS:
        raise ValueError("Unknown SKIP reason.")
    if label != "SKIP":
        reason = ""
    elif not reason:
        raise ValueError("Choose why this is a SKIP.")
    notes = eval_labels.cell(str(notes or "")[:500])
    path = Path(folder) / "labels.csv"
    with _LOCK:
        fields, rows = _rows(folder)
        row = next((item for item in rows if item.get("job_key") == job_key), None)
        if row is None:
            raise LookupError("That posting is not in the labelling sample.")
        previous = {"label": row.get("label", ""), "reason": row.get("reason", ""), "notes": row.get("notes", "")}
        row.update(label=label, reason=reason, notes=notes)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".labels-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        history = os.open(path.with_name("label-history.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(history, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                     "job_key": job_key, "label": label, "reason": reason, "notes": notes,
                                     "previous": previous}) + "\n")
    return {"labelled": sum(map(_labelled, rows)), "total": len(rows)}


def _link(url):
    parts = urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.username:
        return ""
    return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">Open the original posting</a>'


def _page(body, nonce):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            f'<title>Accuracy labels · Northstar</title><style>{STYLE}</style></head><body><main>'
            f'<p><a href="/">Back to Northstar</a></p>{body}</main>'
            f'<script nonce="{escape(nonce)}">{SCRIPT}</script></body></html>')


def render(folder, nonce, csrf_token, key=""):
    """One sampled posting at a time, in sheet order; ``key`` revisits a posting already labelled."""
    try:
        jobs, (_, rows) = _jobs(folder), _rows(folder)
    except (OSError, ValueError, KeyError):
        return _page('<h1>No labelling sample yet</h1><p>Run <code>python eval_labels.py sample</code> on the mini PC '
                     'to draw one.</p>', nonce)
    rows = [row for row in rows if row.get("job_key") in jobs]
    done = sum(map(_labelled, rows))
    index = next((i for i, row in enumerate(rows) if row["job_key"] == key), None)
    if index is None:
        index = next((i for i, row in enumerate(rows) if not _labelled(row)), None)
    header = (f'<p class="muted">{done} of {len(rows)} labelled. Judge each posting for yourself; Northstar\'s own '
              f'verdict is hidden.</p><progress max="{len(rows) or 1}" value="{done}" aria-label="Labelled"></progress>')
    if index is None:
        links = "".join(f'<li><a href="/label?key={quote(row["job_key"], safe="")}">{escape(row.get("company", ""))} — '
                        f'{escape(row.get("title", ""))}</a> · {escape(row.get("label", ""))}</li>' for row in rows)
        return _page(f'<h1>Every posting is labelled</h1>{header}<p>Northstar can now be scored against your labels. '
                     f'Open a posting below to change its label.</p><ul>{links}</ul>', nonce)
    row, job = rows[index], jobs[rows[index]["job_key"]]
    current = (row.get("label") or "").strip().upper()
    options = '<option value="">Why SKIP?</option>' + "".join(
        f'<option value="{name}"{" selected" if row.get("reason") == name else ""}>{name.title()}</option>'
        for name in REASONS)
    neighbours = " · ".join(
        f'<a href="/label?key={quote(rows[other]["job_key"], safe="")}">{text}</a>'
        for other, text in ((index - 1, "Previous"), (index + 1, "Next")) if 0 <= other < len(rows))
    pay = job.get("salary_excerpt") or "No pay text found in the saved posting; check the description."
    buttons = "".join(
        f'<button type="button" class="{name.lower()}" data-label="{name}" aria-pressed="{str(current == name).lower()}">'
        f'{name.title()} ({name[0]})</button>' for name in eval_labels.LABELS)
    body = (f'{header}<p class="muted">Posting {index + 1} of {len(rows)} · {neighbours}</p>'
            f'<h1>{escape(job.get("title", ""))}</h1><p><strong>{escape(job.get("company", ""))}</strong> · '
            f'{escape(job.get("location", ""))}</p><p>{_link(job.get("url", ""))}</p>'
            f'<div class="card"><p><strong>Pay text:</strong> {escape(str(pay))}</p></div>'
            f'<div class="card description">{escape(job.get("description") or "No description was saved.")}</div>'
            f'<form class="decide" id="label-form" data-key="{escape(row["job_key"])}" '
            f'data-token="{escape(csrf_token)}"><div>{buttons}'
            f'<select id="reason" aria-label="Why SKIP">{options}</select>'
            f'<input id="notes" aria-label="Notes" placeholder="Notes (optional)" maxlength="500" '
            f'value="{escape(row.get("notes", ""))}"><span id="label-status" role="status" class="muted"></span>'
            f'</div></form>')
    return _page(body, nonce)
