#!/usr/bin/env python3
"""Serve a private job-screening dashboard on loopback."""

import argparse
from datetime import datetime
import gzip
import hmac
import html
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
from threading import Lock
import time
from urllib.parse import parse_qs, quote, urlsplit
from xml.etree import ElementTree
import zipfile
from zoneinfo import ZoneInfo

import applied_jobs
import application_agent
import application_agent_ui
import application_lifecycle as lifecycle
import ats_preflight
import candidate_profile
import career_analytics
import chat_agent
import dashboard_auth
import discovery_metrics
import escalation
import feedback_loop
import gmail_reader
import history_review
import job_product
import job_results
import job_recheck
import job_validation
import label_review
import lifecycle_sync
import local_inference
import market_intel
import mobile_ui
import northstar_db
import northstar_panels
import northstar_ui
import platform_panels
import private_access
import pwa
import report_email
import resume_brief
import resume_engine
import source_watermarks

ROOT = Path(__file__).resolve().parent
SESSION_DB = ROOT / "dashboard-sessions.sqlite3"
NORTHSTAR_DB = northstar_db.DATABASE
PROFILE_PATH = candidate_profile.PATH
HOST = "127.0.0.1"
PORT = 8765
KEEPALIVE = ROOT / "dashboard-keepalive.lock"
CYCLE_STATUS = ROOT / "cycle-status.json"
RESUME_DIRECTORY = ROOT / "resumes"
WATCHLIST = ROOT / "watchlist.json"
MAX_RESUME_UPLOAD = 10 * 1024 * 1024
MAX_PROFILE_POST = 64 * 1024
MAX_LIFECYCLE_POST = 8 * 1024
LINGER_SECONDS = 3.0
LINGER_BYTES = MAX_RESUME_UPLOAD + 64 * 1024
USER_DETAIL_FIELDS = ("notes", "recruiter_name", "recruiter_email", "recruiter_notes", "outcome")
LOCAL_ZONE = ZoneInfo("America/Chicago")
EMAIL_REVIEW_SECONDS = 600
RESUME_IMPORTS = {
    "approved-template": ("approved-govcio-template.docx", "Approved GovCIO formatting standard"),
    "architecture": ("master-architecture.docx", "Master resume · Architecture"),
    "solutions": ("master-solutions.docx", "Master resume · Solutions Architecture / Presales"),
    "data-engineering": ("master-data-engineering.docx", "Master resume · Data Engineering"),
    "applied-ai": ("master-applied-ai.docx", "Master resume · Applied AI / Forward Deployed"),
}


def escape(value):
    return html.escape(str(value or ""), quote=True)


def safe_url(url):
    try:
        if any(ord(character) < 32 for character in url):
            return ""
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            return ""
        return url
    except ValueError:
        return ""


def local_time(value):
    try:
        return datetime.fromisoformat(value).astimezone(ZoneInfo("America/Chicago")).strftime("%b %d, %Y %I:%M %p %Z")
    except (ValueError, TypeError):
        return "Unavailable"


def render_screening(job):
    result = job.get("validation")
    if not result:
        return '<p class="muted">Not yet checked by the employer-screening pass.</p>'
    place, pay, requirements = result["location"], result["pay"], result["requirements"]
    hints = "".join(
        f"<li><strong>{label}:</strong> {escape(requirements[field] or 'Not disclosed or not isolated')}</li>"
        for field, label in (("travel", "Travel"), ("work_authorization", "Work authorization / clearance"),
                             ("interview", "Interview"), ("employment", "Employment type"))
    )
    evidence = "".join(f"<li>{escape(item)}</li>" for item in requirements["required"])
    components = "".join(f"<li><strong>{escape(label)}:</strong> {escape(value)}</li>"
                         for label, value in pay["other_components"].items())
    blockers = "".join(f"<li>{escape(item)}</li>" for item in result["blockers"])
    review = job.get("user_review", {})
    return f"""
<div class="evidence-grid"><div><strong>Work location</strong><p>{escape(place['detail'])}</p>
<small>{escape(place['evidence'])}</small></div>
<div><strong>Base pay</strong><p>{escape(job['salary_status'])}</p><small>{escape(pay['evidence'])}</small></div></div>
<p class="muted">Employer posting: {escape(result['posting'])} · {escape(local_time(job.get('screened_at')))}</p>
{f'<p class="exclusion"><strong>Excluded:</strong> {escape(result["exclusion"])}</p>' if result["exclusion"] else ''}
{f'<p><strong>Your correction:</strong> {escape(review.get("note"))}</p>' if review.get("note") else ''}
<details><summary>Requirements, pay components, and checks still open</summary>
<p><strong>Employer qualifications:</strong> {requirements['required_count']} extracted; this does not establish that you meet them.</p>
{f'<ul>{evidence}</ul>' if evidence else '<p>No clear qualifications section; check the full posting.</p>'}
<ul>{hints}</ul>{f'<p><strong>Other pay language (not base):</strong></p><ul>{components}</ul>' if components else ''}
<p><strong>Open checks:</strong></p><ul>{blockers}</ul></details>"""


def render_public_intel():
    state = market_intel.read()
    bls = state.get("bls", {})
    ats = state.get("ats", {})
    reference = ats.get("data", {})
    market_rows = "".join(f"<li>{escape(market_intel.describe(row))}</li>" for row in bls.get("data", []))
    market_details = f"<ul>{market_rows}</ul>" if market_rows else "<p>No public observations are cached yet.</p>"
    revision = escape(reference.get("revision") or "Unavailable")
    previous = ats.get("previous", {})
    change = (f'<p>Greenhouse changed since the last saved revision ({escape(previous["revision"])}). '
              'Review the official article before relying on the previous guidance.</p>' if previous else "")
    cap = reference.get("parse_limit_mb")
    limit = f" · published parse limit {cap:g} MB" if cap else ""
    return f"""
<section id="market-ats" class="section"><h2>Market &amp; ATS</h2>
<div class="grid"><article class="panel"><h3>Labor-market context</h3>{market_details}
<p class="muted">Dallas–Fort Worth–Arlington series are not seasonally adjusted; the U.S. information series is.
These are broad labor-market measures, not counts of senior, remote, or $170K+ roles.</p>
<p>Data: {market_intel.source_state(bls)} · Last fetched: {escape(local_time(bls.get("last_success")))}</p>
<p><a href="{market_intel.BLS_REFERENCE}">BLS Dallas–Fort Worth</a> ·
<a href="{market_intel.BLS_URL}CES5000000001">BLS U.S. information payroll series</a></p></article>
<article class="panel"><h3>ATS parser guidance</h3><p>{escape(market_intel.guidance())}</p>
<p>Greenhouse article revision: {revision}{limit} · {market_intel.source_state(ats)} ·
Last checked: {escape(local_time(ats.get("checked_at")))}</p>{change}
<p><a href="{market_intel.GREENHOUSE}">Greenhouse parser documentation</a> ·
<a href="{market_intel.LEVER}">Lever parser documentation</a></p>
<p class="muted">Greenhouse and BLS refresh at most once per day. Lever is a reference link, not a monitored feed.</p></article>
</div></section>""", cap


def render_preflight(limit):
    rows = []
    for item in ats_preflight.inventory(RESUME_DIRECTORY, limit):
        words = f"<p>{item['words']:,} words in document-body XML.</p>" if item["words"] is not None else ""
        flags = "".join(f"<li>{escape(flag)}</li>" for flag in item["flags"])
        details = f"<ul>{flags}</ul>" if flags else "<p>No common layout flags detected.</p>"
        rows.append(f'<article class="resume-compare"><h4>{escape(item["name"])}</h4>{words}{details}</article>')
    return ("".join(rows) if rows else "<p>No résumé DOCX files are available for local preflight.</p>")


def update_watchlist(latest, key, saved, path):
    if not isinstance(key, str) or not key or type(saved) is not bool:
        raise ValueError("Choose a posting and set its saved status.")
    with job_product.exclusive_run(path.with_suffix(".lock")):
        items = applied_jobs.read_json(path, {})
        if saved:
            jobs = applied_jobs.read_json(latest, {}).get("jobs", [])
            job = next((row for row in jobs if row["job_key"] == key), None)
            if job is None:
                raise LookupError("That posting is no longer in the latest run.")
            items[key] = {name: job[name] for name in ("title", "company", "location", "url")}
        else:
            items.pop(key, None)
        gmail_reader.write_private_json(path, items)


def render_resume_versions(key, versions):
    """Generated résumé versions for one posting, with download and comparison links."""
    shell = '<div class="resume-versions" data-job="' + escape(key) + '" aria-live="polite">'
    if not versions:
        return shell + "</div>"
    rows = []
    for row in versions:
        query = f"job_key={quote(key, safe='')}&amp;version={row['version']}"
        status = {"ready_for_review": "Two pages verified", "unvalidated": "Page count not verified",
                  "failed_validation": "Failed validation"}.get(row["status"], row["status"])
        files = (f'<a href="/resume-file?{query}&amp;kind=docx">Word</a>'
                 + (f' · <a href="/resume-file?{query}&amp;kind=pdf">PDF preview</a>' if row.get("pdf_path") else "")
                 + f' · <a href="/resume-compare?{query}">Compare with master</a>')
        rows.append(f'<li>v{row["version"]} · {escape(row["track"])} · {escape(status)} · '
                    f'{escape(local_time(row["created_at"]))} · {files}</li>')
    return (shell + '<details><summary>Generated résumés (' + str(len(versions)) + ')</summary>'
            '<p class="muted">Review before use. Generating a résumé never marks a job as applied.</p><ul>'
            + "".join(rows) + "</ul></details></div>")


def render_resume_compare(audit, record):
    """Side-by-side master versus tailored text from the saved audit record."""
    esc = escape
    rows = []
    for item in resume_engine.side_by_side(audit):
        if not item["changed"]:
            continue
        note = "Moved by relevance" if item.get("moved") else f'Source: {item["source"]}'
        rows.append(f'<tr><th scope="row">{esc(item["slot"])}</th><td>{esc(item["master"])}</td>'
                    f'<td class="changed">{esc(item["tailored"])}<small>{esc(note)}</small></td></tr>')
    checks = audit.get("checks", {})
    names = {"formatting_identical": "Word formatting identical to the master",
             "invariant_text_identical": "Name, employers, titles, dates and education unchanged",
             "every_claim_in_supplied_resumes": "Every changed line exists in your supplied résumés",
             "no_divider_lines": "No divider lines", "exactly_two_pages": "Exactly two pages (rendered)"}
    check_rows = "".join(f'<li>{"✔" if checks.get(key) else "✖"} {esc(label)}</li>' for key, label in names.items())
    coverage = audit.get("coverage", {})
    job = audit.get("job", {})
    problems = "".join(f"<li>{esc(item)}</li>" for item in audit.get("problems", []))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Résumé comparison</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>
body{{font:15px/1.5 system-ui,sans-serif;margin:24px auto;max-width:1100px;padding:0 16px;color:#1b1f24;background:#fff}}
table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #c9d1d9;padding:8px;vertical-align:top;text-align:left}}
td.changed{{background:#e6f4ea}}small{{display:block;color:#57606a}}.muted{{color:#57606a}}.warn{{color:#9a4b00}}
@media (prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}}th,td{{border-color:#30363d}}
td.changed{{background:#12351f}}small,.muted{{color:#9aa4af}}a{{color:#79c0ff}}}}</style></head><body>
<h1>{esc(job.get("title"))} · {esc(job.get("company"))}</h1>
<p class="muted">Version {esc(record.get("version"))} · track: {esc(audit.get("track"))} · master: {esc(audit.get("master", {}).get("file"))}
· requisition {esc(job.get("job_key"))}. Not applied. Review before use.</p>
<p class="warn">{esc(audit.get("headline_note"))}</p>
<h2>Checks</h2><ul>{check_rows}</ul>{f'<h2>Problems</h2><ul>{problems}</ul>' if problems else ''}
<h2>Posting terms</h2><ul><li>On the résumé: {esc(", ".join(coverage.get("in_resume", [])) or "none recognized")}</li>
<li>In your career history but not on this résumé: {esc(", ".join(coverage.get("in_career_history_not_on_resume", [])) or "none")}</li>
<li>Not evidenced anywhere in your supplied résumés (never added): {esc(", ".join(coverage.get("not_evidenced", [])) or "none")}</li></ul>
<h2>Changed text</h2>{'<table><thead><tr><th>Slot</th><th>Master</th><th>Tailored</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table>' if rows else '<p>No text differs from the master.</p>'}
<p><a href="/">Back to Northstar</a></p></body></html>"""


# Loads a posting's large evidence the first time it is opened. The fragment is escaped by the server.
EVIDENCE_SCRIPT = """document.addEventListener('toggle',async event=>{
  const row=event.target;
  if(!(row instanceof HTMLDetailsElement)||!row.matches('.job-row')||!row.open)return;
  const holder=row.querySelector(':scope > .job-evidence[data-evidence]');
  if(!holder||holder.dataset.loaded)return;
  holder.dataset.loaded='1';
  try{
    const response=await fetch('/job-evidence?job_key='+encodeURIComponent(holder.dataset.evidence));
    if(!response.ok)throw new Error(response.status===404?'Reload the page to see this posting’s details.'
      :'This posting’s details could not be loaded.');
    const parsed=new DOMParser().parseFromString(await response.text(),'text/html');
    for(const slot of holder.querySelectorAll('.lazy-slot')){
      const part=parsed.querySelector('body > [data-slot="'+slot.dataset.slot+'"]');
      slot.replaceWith(...(part?part.childNodes:[]));
    }
  }catch(error){
    delete holder.dataset.loaded;
    const slot=holder.querySelector('.lazy-slot');
    if(slot){slot.textContent=error.message;slot.classList.add('error');}
  }
},true);"""


def job_evidence_parts(job, comparison):
    """The large, read-only parts of a posting card: screening, résumé comparison, description and drafts."""
    selected = job.get("model_selected_quotes")
    draft = (f'<details><summary>Model-selected source quotes</summary>'
             f'<p>Quotes are matched to source text, not independently verified claims or a fit score.</p>'
             f'<strong>Job description</strong><ul>'
             + "".join(f"<li>{escape(q)}</li>" for q in selected["job_quotes"])
             + f'</ul><strong>Résumé excerpts</strong><ul>'
             + "".join(f"<li>{escape(q)}</li>" for q in selected["resume_quotes"])
             + '</ul></details>' if selected else "")
    model_error = (f'<p>Local-model draft unavailable: {escape(job["model_draft_error"])}</p>'
                   if job.get("model_draft_error") else "")
    description = escape(job.get("description", ""))
    return {
        "summary": f'{northstar_panels.render_fit(job)}{render_screening(job)}',
        "compare": comparison,
        "description": f'<div class="description">{description or "Not available from this source."}</div>',
        "drafts": f'{draft}{model_error}',
    }


def evidence_slot(name):
    waiting = '<p class="muted">Loading…</p>' if name in {"summary", "description"} else ""
    return f'<div class="lazy-slot" data-slot="{name}">{waiting}</div>'


def render(report, cycle=None, csrf_token="", history=(), script_nonce="", watchlist=None, resume_state=None,
           extras=None, deferred=None):
    """The dashboard page. With a ``deferred`` dict, each card's large evidence is stored there by job key and the
    browser fetches it when the posting is opened, so a thousand postings stay usable on a phone."""
    cycle = cycle or {}
    watchlist = watchlist or {}
    resume_state = resume_state or {}
    extras = extras or {}
    master_state = resume_state.get("masters", {})
    resume_versions = resume_state.get("versions", {})
    esc = escape
    counts = report["counts"]
    sources = "".join(
        f"<li><strong>{esc(name)}</strong>: {esc(info['status'])}; "
        f"{esc(info.get('matches', 0))} matching leads"
        + (f" — {esc(info.get('queries_complete'))}/{esc(info.get('queries_attempted'))} bounded queries complete"
           if "queries_attempted" in info else "")
        + (f" — {esc(info['error'])}" if info.get("error") else "")
        + ("<ul>" + "".join(f"<li>{esc(issue)}</li>" for issue in info.get("issues", [])) + "</ul>"
           if info.get("issues") else "") + "</li>"
        for name, info in report["source_coverage"].items()
    )
    warnings = "".join(f"<li>{esc(item)}</li>" for item in report["coverage_limitations"])
    families = "".join(
        f"<li><strong>{esc(name)}</strong>: {esc(info.get('matches', 0))} discovered lead(s); "
        f"{esc(info.get('notice', 'Counts reflect retrieved postings only.'))}</li>"
        for name, info in report.get("job_family_coverage", {}).items()
    )
    stage_names = {
        "application_evidence": "Application history",
        "recent_applications": "Recent application email scan",
        "gmail_alerts": "LinkedIn / Indeed email alerts",
        "resume_review": "Resume evidence review",
        "job_discovery": "Employer job search",
        "market_intel": "Public market and ATS references",
    }
    stages = cycle.get("stages", report.get("cycle_stages", []))
    agent_cards = "".join(
        f'<article class="agent"><span class="pill {esc(stage.get("status", "unknown"))}">'
        f'{esc(stage.get("status", "unknown").upper())}</span>'
        f'<h3>{esc(stage_names.get(stage.get("name"), stage.get("name", "Agent")))}</h3>'
        f'<p>{esc(stage.get("detail") or "No additional status detail.")}</p></article>'
        for stage in stages
    )
    model = report.get("model_agent", {})
    agent_cards += (
        '<article class="agent"><span class="pill">LOCAL</span><h3>Resume evidence reviewer</h3>'
        f'<p>{esc(model.get("completed", 0))} reviewed this run; '
        f'{esc(model.get("reused", 0))} reused; {esc(model.get("remaining", 0))} remain in queue. '
        f'{esc(len(model.get("failures", [])))} draft failures.</p></article>'
    )
    resume_comparisons = {}
    public_intel, parse_limit = render_public_intel()
    imported = []
    for slot, (filename, label) in RESUME_IMPORTS.items():
        present = (RESUME_DIRECTORY / filename).is_file()
        state = master_state.get(slot) or ("AVAILABLE" if present else "NEEDED")
        pill = {"AVAILABLE": ("succeeded", "AVAILABLE"), "DERIVED": ("deferred", "DERIVED · REVIEW"),
                "NEEDED": ("deferred", "NEEDED")}.get(state, ("deferred", "NEEDED"))
        note = ""
        if state == "DERIVED" and slot == "approved-template":
            note = ('<p class="muted">No original GovCIO file was supplied. The format shown here was measured from '
                    'your example résumés. Upload the original to replace it.</p>')
        elif state == "DERIVED":
            note = ('<p class="muted">Built from your supplied résumés; text copied verbatim, not independently '
                    'verified. Review it, then replace or approve it.</p>')
        imported.append(
            f'<article class="resume-compare"><h4>{esc(label)}</h4>'
            f'<p>Status: <span class="pill {pill[0]}">{pill[1]}</span></p>{note}'
            f'<form class="resume-upload" data-slot="{esc(slot)}" data-replace="{"true" if present else "false"}">'
            f'<input type="file" accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document" '
            f'aria-label="Select {esc(label)}" required>'
            f'<button class="button" type="submit">{"Replace" if present else "Add"} source document</button>'
            f'<span class="upload-result" aria-live="polite"></span></form></article>'
        )
    for job in report["jobs"]:
        comparisons = job.get("resume_evidence", [])
        comparison_html = []
        for item in comparisons:
            coverage = item.get("keyword_evidence_coverage", {})
            percent = coverage.get("percent")
            ratio = f"{coverage.get('matched', 0)}/{coverage.get('recognized', 0)}"
            label = "Not measured" if percent is None else f"{percent}% ({ratio} terms)"
            matched = ", ".join(item.get("matched_terms", [])) or "None found in this document"
            missing = ", ".join(item.get("not_found_in_document", [])) or "None"
            excerpts = "".join(
                f"<li><strong>{esc(name)}</strong>: {esc(evidence.get('excerpt'))}</li>"
                for name, evidence in item.get("evidence", {}).items()
            )
            comparison_html.append(
                f'<article class="resume-compare"><h4>{esc(item.get("document"))}</h4>'
                f'<p><strong>Keyword evidence coverage:</strong> {esc(label)}'
                ' <span class="muted">(not a job-fit or qualification score)</span></p>'
                f'<p><strong>Terms found:</strong> {esc(matched)}</p>'
                f'<p><strong>Not found in this document:</strong> {esc(missing)}'
                ' <span class="muted">(not proof of missing experience)</span></p>'
                f'<ul>{excerpts}</ul></article>'
            )
        resume_comparisons[job.get("job_key", "")] = (
            "".join(comparison_html) if comparison_html else
            '<p>No résumé comparisons are available for this posting.</p>'
        )
    cards = {lane: [] for lane in ("shortlist", "needs_review", "excluded")}
    latest_jobs = [job for job in report["jobs"] if job.get("result_in_latest") is not False]
    evidence_counts = {lane: sum(job.get("validation", {}).get("lane") == lane for job in latest_jobs)
                       for lane in cards}
    job_options = []
    current_jobs = {job.get("job_key") for job in report["jobs"]}
    preferred = sum(job.get("validation", {}).get("lane") == "shortlist"
                    and job["validation"]["location"].get("arrangement") in {"remote", "hybrid"}
                    for job in report["jobs"])
    saved_rows = []
    for key, item in watchlist.items():
        url = safe_url(item["url"])
        saved_rows.append(
            f'<li><strong>{esc(item["title"])}</strong> · {esc(item["company"])} · {esc(item["location"])}'
            f'<p>{"In the latest search" if key in current_jobs else "Not seen in latest search; current status unknown."}</p>'
            + (f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">Open employer posting</a> ' if url else "")
            + f'<button type="button" class="button watch-job" data-key="{esc(key)}" data-save="false">Remove</button></li>'
        )
    for job in report["jobs"]:
        key = job.get("job_key", "")
        result_key = job.get("result_key", key)
        visibility = job.get("result_visibility", "active")
        validation = job.get("validation", {})
        lane = validation.get("lane", "needs_review")
        arrangement = validation.get("location", {}).get("arrangement", "unknown")
        pay = validation.get("pay", {})
        pay_label = job_validation.pay_band(pay) or "Base unverified"
        floor = pay.get("minimum_base") or job_validation.MIN_BASE
        verify_pay = job_validation.pay_assessment(pay, floor) == "verify"
        label = {"shortlist": "Shortlisted", "needs_review": "Needs verification", "excluded": "Screened out"}[lane]
        if lane == "needs_review":
            if job.get("user_review", {}).get("flag"):
                label = "Correction needs review"
            elif validation.get("location", {}).get("status") != "verified":
                label = "Location unverified"
            elif pay.get("status") == "overlaps":
                label = f"Band dips below ${floor:,}"
            elif pay.get("status") == "unverified":
                label = "Annual base unverified"
            elif arrangement == "unspecified":
                label = "Work arrangement unverified"
            elif validation.get("requirements", {}).get("travel_flag"):
                label = "Travel needs review"
        if verify_pay and lane != "excluded":
            label += " · Verify attainable pay"
        job_options.append(f'<option value="{esc(key)}">{esc(job["company"])} — {esc(job["title"])}'
                           f' · {esc(job["location"])} · {esc(key)}</option>')
        url = safe_url(job["url"])
        link = (f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">Open posting</a>'
                if url else "<span>Posting link unavailable</span>")
        parts = job_evidence_parts(job, resume_comparisons[key])
        if deferred is not None:
            deferred[key] = "".join(f'<div data-slot="{name}">{html}</div>' for name, html in parts.items())
            parts = {name: evidence_slot(name) for name in parts}
        cards[lane].append(
            # The selection box sits beside <summary>, not inside it: a control may not be nested in another control.
            '<div class="job-item"><label class="result-selection"><input type="checkbox" class="select-result" '
            f'aria-label="Select {esc(job["title"])} at {esc(job["company"])}"></label>'
            f'<details class="job-row" data-result-key="{esc(result_key)}" data-visibility="{esc(visibility)}" '
            f'data-applied="{"true" if job.get("result_applied", job.get("application_status") == "confirmed") else "false"}" '
            f'{"hidden " if visibility != "active" else ""}data-lane="{esc(lane)}" data-arrangement="{esc(arrangement)}" '
            f'data-search="{esc(" ".join([job["title"], job["company"], job["location"], key, *job.get("recognized_keywords", [])]))}">'
            f'<summary><span><strong>{esc(job["title"])}</strong><small>{esc(job["company"])} · {esc(job["location"])}</small></span>'
            f'<span class="row-pay"><strong>{esc(pay_label)}</strong><small>{esc(label)}'
            f'{" · New" if job.get("new_since_previous_run") else ""}</small>{northstar_panels.fit_badge(job)}</span></summary>'
            '<div class="job-evidence"' + (f' data-evidence="{esc(key)}"' if deferred is not None else "") + '>'
            f'<p class="result-state">{esc(visibility.capitalize())}'
            f'{(" · Dismissal reason: " + esc(job.get("dismissal_reason"))) if job.get("dismissal_reason") else ""}</p>'
            f'<p class="result-reconsidered muted">{esc(job.get("result_reconsidered"))}</p>'
            + ('<p class="muted">Not seen in the latest search; current employer posting status is unknown.</p>'
               if job.get("result_in_latest") is False else '') +
            f'<div class="toolbar result-actions">'
            f'<button type="button" class="button result-action" data-action="dismiss">Dismiss</button>'
            f'<button type="button" class="button result-action" data-action="archive">Archive result</button>'
            f'<button type="button" class="button result-action" data-action="restore">Restore / reconsider</button></div>'
            f'<p class="muted">{esc(job["location"])} · {esc(job["source"])} · {esc(key)}</p>'
            + (f'<p class="muted">Also in your {esc(", ".join(job["alert_matches"]))} job alerts.</p>'
               if job.get("alert_matches") else '') +
            f'{parts["summary"]}'
            f'<div class="toolbar">{link}'
            f'<button type="button" class="button use-chat" data-job="{esc(key)}">Review in chat</button>'
            f'<button type="button" class="button watch-job" data-key="{esc(key)}" '
            f'data-save="{"false" if key in watchlist else "true"}">'
            f'{"Remove from watchlist" if key in watchlist else "Save to watchlist"}</button>'
            f'<a class="button" href="/resume-brief?id={quote(key, safe="")}">Résumé brief</a>'
            + (f'<a class="button" href="/second-opinion?job={quote(key, safe="")}">Second opinion</a>'
               if escalation.offered(job) and job.get("result_in_latest") is not False else '') +
            f'<button type="button" class="button generate-resume" data-job="{esc(key)}">Generate tailored résumé</button></div>'
            f'{render_resume_versions(key, resume_versions.get(key, []))}'
            f'{northstar_panels.lifecycle_shell(key)}'
            f'<details><summary>Compare résumé evidence for this posting</summary>'
            f'<p class="muted">Literal text matches only; not a fit score or proof of experience.</p>'
            f'{parts["compare"]}</details>'
            f'<details><summary>Full available description</summary>'
            f'{parts["description"]}</details>'
            f'{parts["drafts"]}</div></details></div>'
        )
    alert_cards = []
    for lead in report.get("job_alerts", []):
        url = safe_url(lead.get("url", ""))
        link = (f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">Open alert link</a>'
                if url else "<span>Link unavailable</span>")
        alert_cards.append(
            '<article class="card"><div class="eyebrow">HOLD · UNVERIFIED EMAIL LEAD</div>'
            f'<h3>{esc(lead.get("label") or lead.get("email_subject") or "Job alert")}</h3>'
            f'<p>{esc(lead.get("source"))} · {esc(lead.get("email_date"))}</p>'
            f'<p>Full description, location, compensation, and application history have not been verified.</p>{link}</article>'
        )
    conversation = []
    for item in history[-16:]:
        conversation.append(
            f'<article class="chat-message"><p><strong>You</strong></p><p>{esc(item.get("question"))}</p>'
            f'<p><strong>Local assistant</strong></p><p>{esc(item.get("answer"))}</p></article>'
        )
        for citation in item.get("citations", []):
            url = safe_url(citation.get("url", ""))
            if url:
                conversation.append(
                    f'<p class="citation">Source: <a href="{esc(url)}" target="_blank" '
                    f'rel="noopener noreferrer">{esc(citation.get("title"))} · '
                    f'{esc(citation.get("company"))}</a></p>'
                )
    fit_counts = counts.get("fit") or {}
    fit_line = (f"Fit recommendations: {fit_counts.get('apply', 0)} APPLY · {fit_counts.get('maybe', 0)} MAYBE · "
                f"{fit_counts.get('needs_verification', 0)} need verification · {fit_counts.get('skip', 0)} SKIP · "
                f"{fit_counts.get('already_applied', 0)} already applied." if fit_counts else "")
    report_link = '<a href="/report">Download readable search report</a>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">{pwa.VIEWPORT}
<meta name="color-scheme" content="dark light">{pwa.HEAD_TAGS}<title>Northstar — Search desk</title>
<style>{northstar_ui.DASHBOARD_STYLE}{northstar_panels.STYLE}{application_agent_ui.STYLE}{history_review.STYLE}{mobile_ui.STYLE}</style></head><body><div class="shell">
<aside class="sidebar" aria-label="Northstar workspace">
<a class="brand" href="#jobs"><span class="brand-mark" aria-hidden="true"></span><span class="brand-text">Northstar<small>Career workspace</small></span></a>
<nav class="nav" aria-label="Workspace">
<div class="nav-label">Workspace</div>
<a href="#jobs"><span class="nav-icon" aria-hidden="true">⌂</span>Search desk</a>
<a href="#pipeline"><span class="nav-icon" aria-hidden="true">▦</span>Pipeline</a>
<a href="#application-agent"><span class="nav-icon" aria-hidden="true">▤</span>Application review</a>
<a href="#watchlist"><span class="nav-icon" aria-hidden="true">◇</span>Watchlist<span class="nav-count">{len(watchlist)}</span></a>
<a href="#chat"><span class="nav-icon" aria-hidden="true">⌁</span>Chat &amp; corrections</a>
<a href="#resume-lab"><span class="nav-icon" aria-hidden="true">▤</span>Résumé studio</a>
<a href="#profile"><span class="nav-icon" aria-hidden="true">☰</span>Profile</a>
<div class="nav-label">Intelligence</div>
<a href="#analytics"><span class="nav-icon" aria-hidden="true">◔</span>Analytics</a>
<a href="#market-ats"><span class="nav-icon" aria-hidden="true">↗</span>Market &amp; ATS</a>
<a href="#agents"><span class="nav-icon" aria-hidden="true">◎</span>Agents</a>
<a href="#coverage"><span class="nav-icon" aria-hidden="true">≡</span>Sources</a>
{extras.get("eval_link", "")}<a href="/email-preview"><span class="nav-icon" aria-hidden="true">✉</span>Gmail</a>
</nav>
<div class="sidebar-bottom"><strong><span class="local-dot" aria-hidden="true"></span>Local workspace</strong>Private data · on this mini PC</div>
</aside>
<div class="workspace">
<header class="topbar">
<div class="topbar-context"><strong id="view-title">Search desk</strong><small>Latest run · {esc(local_time(report["completed_at"]))}</small></div>
<div class="header-actions">
<form id="run-form"><input type="hidden" name="csrf" value="{esc(csrf_token)}"><button class="button primary" type="submit">↻ &nbsp;Run search cycle now</button><span id="run-result" aria-live="polite"></span></form>
<button class="button quiet" id="theme-toggle" type="button" aria-pressed="false" hidden>Light mode</button>
<button class="button quiet" id="sign-out" type="button">Sign out</button><span id="sign-out-result" aria-live="polite"></span>
</div></header>
<div class="content"><main class="main-content">
<section id="overview" class="hero">{extras.get("run_alert", "")}<div class="hero-heading"><div>
<h1>Search desk</h1>
<p class="lead"><strong>{preferred}</strong> shortlisted Texas-remote or DFW-hybrid postings in the latest search.</p>
</div><span class="scope">Dallas–Fort Worth &nbsp;·&nbsp; Texas remote</span></div>
<div class="metrics">
<div class="metric shortlisted"><span class="metric-label">Evidence shortlist</span><strong>{counts.get("shortlist", 0)}</strong><small>Clear the evidence screen</small></div>
<div class="metric review"><span class="metric-label">Need verification</span><strong>{counts.get("needs_review", counts["hold"])}</strong><small>Open eligibility checks</small></div>
<div class="metric excluded"><span class="metric-label">Screened out</span><strong>{counts.get("excluded", counts["skip_confirmed_application"])}</strong><small>Excluded by evidence</small></div>
<div class="metric alerts"><span class="metric-label">Unverified alerts</span><strong>{len(report.get("job_alerts", []))}</strong><small>Email leads to verify</small></div>
</div>
<div class="screening-distribution" aria-label="Employer posting evidence distribution">
<div class="distribution-label"><strong>{len(latest_jobs)} employer postings</strong><span>{counts.get("new_since_previous_run", 0)} new in latest run</span></div>
<div class="distribution-track" role="img" aria-label="{evidence_counts['shortlist']} shortlisted, {evidence_counts['needs_review']} need verification, {evidence_counts['excluded']} screened out">
{''.join(f'<span class="distribution-segment {lane}" style="flex:{evidence_counts[lane]}"></span>' for lane in ("shortlist","needs_review","excluded") if evidence_counts[lane])}
</div></div>
<p class="evidence-note">Shortlisted is not a recommendation or fit score. Application history and qualifications still need review. Open a posting for its explainable fit score and the checks still open. {esc(fit_line)}</p></section>
<section id="jobs" class="section"><div class="toolbar"><h2>Employer postings</h2>{report_link}</div>
<div class="filters" hidden>
<label>Find a role, employer or skill<input id="job-query" type="search" placeholder="Title, company, location, skill or requisition"></label>
<label>Work arrangement<select id="job-arrangement"><option value="">Any arrangement</option><option value="remote">Texas-eligible remote</option><option value="hybrid">DFW hybrid</option><option value="onsite">DFW onsite</option><option value="unknown">Unknown or unspecified</option></select></label>
<label>Review status<select id="job-lane"><option value="">All statuses</option><option value="shortlist">Shortlisted</option><option value="needs_review">Needs verification</option><option value="excluded">Screened out</option></select></label></div>
<div id="result-controls" class="result-controls" hidden>
<label>Result view<select id="job-visibility"><option value="active">Active</option><option value="dismissed">Dismissed</option><option value="archived">Archived</option><option value="applied">Applied</option><option value="cleared">Cleared results</option></select></label>
<label>Optional dismissal reason<input id="dismissal-reason" type="text" maxlength="{job_results.MAX_REASON}" placeholder="Local note for future calibration"></label>
<div class="toolbar">
<label class="result-selection"><input id="select-all-results" type="checkbox">Select visible results</label>
<span id="result-selection-count" role="status">0 selected</span>
<button type="button" class="button bulk-result-action" data-action="dismiss">Dismiss selected</button>
<button type="button" class="button bulk-result-action" data-action="archive">Archive selected</button>
<button type="button" class="button bulk-result-action" data-action="restore">Restore selected</button>
<button type="button" class="button quiet" id="clear-results">Clear Results</button></div>
<p class="muted">Visibility only: no historical records are deleted. Clear Results hides the visible active results; restore them from Cleared results. Evidence totals describe the latest search, before visibility filters. Reasons do not change scoring policy.</p>
<p><span id="result-action-status" role="status"></span> <button type="button" class="button" id="undo-results" hidden>Undo last action</button></p></div>
<p id="job-filter-result" role="status"></p>
{history_review.section(latest_jobs, safe_url, local_time(report["completed_at"]), extras.get("history_receipts"))}
<details class="job-group shortlist" open><summary>Employer shortlist ({len(cards['shortlist'])})</summary>
{''.join(cards['shortlist']) or '<p>No posting currently clears the evidence screen.</p>'}</details>
<details class="job-group needs-review"><summary>Needs verification ({len(cards['needs_review'])})</summary>{''.join(cards['needs_review'])}</details>
<details class="job-group excluded"><summary>Screened out ({len(cards['excluded'])})</summary>{''.join(cards['excluded'])}</details>
<details class="alert-group"><summary>Unverified alert links ({len(alert_cards)})</summary>
<p class="muted">From Gmail, not direct LinkedIn or Indeed job-board results.</p>
{''.join(alert_cards) or '<p>No extracted job-alert links are available.</p>'}</details></section>
{extras.get("pipeline") or northstar_panels.render_pipeline([], {})}
{application_agent_ui.section()}
<section id="watchlist" class="section"><h2>Watchlist</h2>
<p class="lead">Saved postings stay here even if a later search doesn't find them.</p>
<p id="watch-result" role="status"></p>{f'<ul>{''.join(saved_rows)}</ul>' if saved_rows else '<p>No saved postings yet.</p>'}</section>
<section id="agents" class="section"><h2>Agent operations</h2><p class="lead">The scheduled cadence is three times daily: 8 AM, noon and 5 PM Central. The Run search cycle action uses the same guarded workflow.</p>
{extras.get("operations", "")}
<h3>Live service status</h3>
<p id="agent-live-status" class="lead" aria-live="polite">Loading live service status…</p>
<div class="grid" id="agent-grid">{agent_cards or '<p>No cycle status has been recorded yet.</p>'}</div>
<div class="card"><strong>Local model queue:</strong> {esc(model.get("completed", 0))} reviewed · {esc(model.get("reused", 0))} reused · {esc(model.get("remaining", 0))} still queued.
 Quotes are checked against source text; they are not resume scoring.</div></section>
<section id="coverage" class="section"><h2>Search coverage</h2><div class="panel"><h3>Job families in retrieved postings</h3><ul>{families or "<li>Not available in this saved run.</li>"}</ul>
<details><summary>Source health and known limits</summary><ul>{sources}</ul><ul>{warnings}</ul></details></div>{extras.get("discovery") or northstar_panels.render_discovery(None)}{extras.get("platforms") or platform_panels.render_platforms(report.get("platform_sources", []))}</section>
{public_intel}
{extras.get("analytics") or northstar_panels.render_analytics(None)}
{northstar_panels.profile_section()}
<section id="resume-lab" class="section"><h2>Résumé studio</h2><div class="notice"><strong>Masters are derived from your supplied résumés, not independently verified.</strong>
Every sentence in a generated résumé is copied from your own résumés; nothing new is written. Each tailored Word file keeps the master's exact formatting, is rendered to confirm two pages, and is saved with an audit record. Generating a résumé never marks a job as applied. Files stay on this mini PC. Keyword evidence is not a fit score.</div>
<div class="grid">{''.join(imported)}</div>
<details><summary>Local ATS layout preflight</summary>
<p class="muted">Checks DOCX text and layout locally; never uploads a file to a vendor. This is not a parser simulation, a fit score, or a rendered page-count check.</p>
{render_preflight(parse_limit)}</details>
<p>Open any employer posting to compare recognized terms in its description with each supplied résumé example.</p></section>
<section id="chat" class="section"><h2>Chat & corrections</h2><div class="chat-layout"><div>
<label for="chat-job">Focus on a posting</label>
<select id="chat-job"><option value="">General search questions</option>{''.join(job_options)}</select>
<div id="conversation">{''.join(conversation) or '<p class="lead">Ask about a company, role, saved search, résumé evidence, source, or why a lead is on HOLD.</p>'}</div>
<form id="chat-form"><input type="hidden" name="csrf" value="{esc(csrf_token)}"><label for="question">Your question</label>
<textarea id="question" name="question" maxlength="{chat_agent.MAX_QUESTION}" placeholder="Ask about market trends, ATS parsing, or evidence and gaps for a posting." required></textarea>
<button class="button primary" type="submit">Ask the local assistant</button> <span id="chat-result" aria-live="polite"></span></form>
<form id="review-form" class="panel"><strong>Update the selected posting</strong>
<label for="review-action">Action</label><select id="review-action">
<option value="recheck">Recheck the employer posting</option><option value="flag_location">Correct the location or work arrangement</option>
<option value="flag_pay">Correct the base-pay evidence</option><option value="flag_requirements">Correct a qualification or requirement</option>
<option value="applied">I already applied to this requisition</option><option value="not_applied">I confirm I have not applied to this requisition</option>
<option value="reset_history">Undo my not-applied confirmation</option>
<option value="confirm_location">I checked: Texas residents are eligible (U.S. remote posting)</option>
<option value="undo_location">Undo my eligibility confirmation</option>
<option value="clear_flag">Clear my unresolved correction</option></select>
<label for="review-note">Your evidence or note</label><textarea id="review-note" maxlength="600" placeholder="For example: the employer says this is onsite, not hybrid."></textarea>
<button class="button" type="submit">Save and update</button> <span id="review-result" role="status"></span></form></div>
<aside class="chat-side panel"><strong>Private local inference</strong><p>Qwen runs on the mini PC. Chat uses saved search results and source excerpts, not Gmail message bodies. Answers may be wrong; check linked evidence.</p>
<p>Corrections recheck the exact employer posting when supported, save your note, and rerank the list. Chat cannot run commands, apply, or email.</p></aside></div></section>
</main><footer class="footer">Northstar · Local job-search workspace · No external frontend services</footer></div></div></div>{mobile_ui.chrome(len(watchlist))}
<script nonce="{esc(script_nonce)}">
{northstar_ui.NAVIGATION_SCRIPT}
const csrf={json.dumps(csrf_token)};
const filters=document.querySelector('.filters');
const query=document.getElementById('job-query'), arrangement=document.getElementById('job-arrangement'), lane=document.getElementById('job-lane');
const resultView=document.getElementById('job-visibility');
const groups=[...document.querySelectorAll('.job-group')].map(group=>[group,[...group.querySelectorAll('.job-row')],group.open]);
function filterJobs(){{
  const terms=query.value.toLowerCase().trim().split(/\\s+/).filter(Boolean);
  const filtering=Boolean(terms.length||arrangement.value||lane.value||resultView.value!=='active');
  let total=0;
  for(const [group,rows,initiallyOpen] of groups){{
    let matches=0;
    for(const row of rows){{
      const place=row.dataset.arrangement;
      const actual=['remote','hybrid','onsite'].includes(place)?place:'unknown';
      row.hidden=!(terms.every(term=>row.dataset.search.toLowerCase().includes(term))
        &&(!arrangement.value||arrangement.value===actual)&&(!lane.value||lane.value===row.dataset.lane)
        &&(resultView.value==='applied' ? row.dataset.applied==='true'&&row.dataset.visibility==='active'
          : row.dataset.visibility===resultView.value));
      if(row.hidden)row.parentElement.querySelector('.select-result').checked=false;
      if(!row.hidden)matches++;
    }}
    group.hidden=!matches;
    group.open=filtering?matches>0:initiallyOpen;
    const summary=group.querySelector(':scope > summary');
    summary.textContent=summary.textContent.replace(/\\(\\d+\\)$/, '('+matches+')');
    total+=matches;
  }}
  document.getElementById('job-filter-result').textContent=total
    ? `${{total}} matching employer postings`:'No employer postings match these filters.';
  document.dispatchEvent(new Event('result-filtered'));
}}
filters.addEventListener('input',filterJobs);
filters.hidden=false;
document.getElementById('sign-out').addEventListener('click',async()=>{{try{{const r=await fetch('/api/sign-out',{{method:'POST',headers:{{'X-CSRF-Token':csrf}}}});if(!r.ok&&r.status!==401)throw new Error('Could not sign out. Try again.');location.replace('/');}}catch(e){{document.getElementById('sign-out-result').textContent=e.message;}}}});
const liveStatus=document.getElementById('agent-live-status');
async function refreshAgentStatus(){{try{{const response=await fetch('/api/status');const data=await response.json();if(!response.ok)throw new Error(data.error||'Status unavailable.');const scheduler=(data.timer.match(/ActiveState=(\\S+)/)||[])[1]||'unknown';const timerSub=(data.timer.match(/SubState=(\\S+)/)||[])[1]||'unknown';const active=(data.service.match(/ActiveState=(\\S+)/)||[])[1]||'unknown';const sub=(data.service.match(/SubState=(\\S+)/)||[])[1]||'unknown';const cycle=data.cycle||{{}};const stages=(cycle.stages||[]).map(stage=>stage.name+': '+stage.status).join(' · ');liveStatus.textContent='Schedule: '+scheduler+' ('+timerSub+') · On-demand cycle: '+active+' ('+sub+') · Latest cycle: '+(cycle.status||'unknown')+(stages?' · '+stages:'');}}catch(error){{liveStatus.textContent='Live status unavailable: '+error.message;}}}}
refreshAgentStatus();setInterval(refreshAgentStatus,5000);
const runForm=document.getElementById('run-form');
runForm.addEventListener('submit',async e=>{{e.preventDefault();const out=document.getElementById('run-result');out.textContent='Requesting cycle…';try{{const r=await fetch('/api/run',{{method:'POST',headers:{{'X-CSRF-Token':csrf}}}});const d=await r.json();if(!r.ok)throw new Error(d.error||'Could not start the cycle.');out.textContent=d.message;out.className='success';refreshAgentStatus();}}catch(x){{out.textContent=x.message;out.className='error';}}}});
const chatForm=document.getElementById('chat-form');
const jobPicker=document.getElementById('chat-job');
const question=document.getElementById('question');
document.querySelectorAll('.use-chat').forEach(button=>button.addEventListener('click',()=>{{
  jobPicker.value=button.dataset.job;location.hash='chat';selectWorkspace(true);question.focus({{preventScroll:true}});
}}));
async function postJSON(route,payload){{
  const r=await fetch(route,{{method:'POST',headers:{{'Content-Type':'application/json','X-CSRF-Token':csrf}},body:JSON.stringify(payload)}});
  const d=await r.json();if(!r.ok)throw new Error(d.error||'Request did not complete.');return d;
}}
{northstar_ui.RESULT_SCRIPT}
{history_review.SCRIPT}
{EVIDENCE_SCRIPT}
document.querySelectorAll('.watch-job').forEach(button=>button.addEventListener('click',async()=>{{
  button.disabled=true;
  try{{
    const saved=button.dataset.save==='true';
    await postJSON('/api/watchlist',{{key:button.dataset.key,saved}});
    location.hash='watchlist';
    location.reload();
  }}catch(error){{
    const status=document.getElementById('watch-result');
    status.textContent=error.message;
    location.hash='watchlist';
    button.disabled=false;
  }}
}}));
chatForm.addEventListener('submit',async e=>{{
  e.preventDefault();
  const out=document.getElementById('chat-result'), button=chatForm.querySelector('button'), input=question.value;
  out.textContent='Thinking locally…';out.className='';button.disabled=true;
  try{{
    const d=await postJSON('/api/chat',{{question:input,job_key:jobPicker.value}});
    const thread=document.getElementById('conversation');
    const row=document.createElement('article');row.className='chat-message';
    const q=document.createElement('p');q.textContent='You: '+input;
    const a=document.createElement('p');a.textContent='Northstar: '+d.answer;
    row.append(q,a);thread.append(row);
    for(const c of d.citations||[]){{
      const p=document.createElement('p');p.className='citation';const link=document.createElement('a');
      link.href=c.url;link.target='_blank';link.rel='noopener noreferrer';
      link.textContent='Source: '+c.title+' · '+c.company;p.append(link);thread.append(p);
    }}
    if(question.value===input)question.value='';
    thread.scrollIntoView({{block:'end',behavior:'smooth'}});out.textContent='';
  }}catch(x){{out.textContent=x.message;out.className='error';}}finally{{button.disabled=false;}}
}});
const reviewForm=document.getElementById('review-form');
reviewForm.addEventListener('submit',async e=>{{
  e.preventDefault();
  const out=document.getElementById('review-result'), button=reviewForm.querySelector('button');
  if(!jobPicker.value){{out.textContent='Select a posting first.';out.className='error';return;}}
  out.textContent='Updating the saved posting…';out.className='';button.disabled=true;
  try{{
    const d=await postJSON('/api/review',{{job_key:jobPicker.value,action:document.getElementById('review-action').value,
                                         note:document.getElementById('review-note').value}});
    out.textContent=d.title+' · '+d.message+' · '+d.location+' · '+d.pay+' ';
    const link=document.createElement('a');link.href='/#jobs';link.textContent='Reload the updated shortlist';
    link.addEventListener('click',e=>{{e.preventDefault();location.hash='jobs';location.reload();}});
    out.append(link);out.className='success';
  }}catch(x){{out.textContent=x.message;out.className='error';}}finally{{button.disabled=false;}}
}});
document.querySelectorAll('.generate-resume').forEach(button=>button.addEventListener('click',async()=>{{
  const holder=button.closest('.job-evidence').querySelector('.resume-versions');
  button.disabled=true;const original=button.textContent;button.textContent='Generating and rendering…';
  const note=document.createElement('p');note.setAttribute('role','status');holder.prepend(note);
  try{{
    const d=await postJSON('/api/resume-generate',{{job_key:button.dataset.job}});
    if(d.status==='ready_for_review'||d.status==='unvalidated'){{note.textContent=d.message+' Reloading…';note.className='success';setTimeout(()=>{{location.hash='jobs';location.reload();}},900);}}
    else{{note.textContent=d.message;note.className='error';}}
  }}catch(x){{note.textContent=x.message;note.className='error';}}finally{{button.disabled=false;button.textContent=original;}}
}}));
document.querySelectorAll('.resume-upload').forEach(form=>form.addEventListener('submit',async e=>{{e.preventDefault();const file=form.querySelector('input[type=file]').files[0];const out=form.querySelector('.upload-result');if(!file)return;out.textContent='Validating local DOCX…';try{{const replace=form.dataset.replace==='true';if(replace&&!window.confirm('Replace this mini-PC source document with the selected file?')){{out.textContent='Not changed.';return;}}const headers={{'X-CSRF-Token':csrf,'Content-Type':'application/octet-stream'}};if(replace)headers['X-Resume-Replace']='1';const r=await fetch('/api/resumes/'+encodeURIComponent(form.dataset.slot),{{method:'POST',headers,body:file}});const d=await r.json();if(!r.ok)throw new Error(d.error||'Document import failed.');out.textContent=d.message;out.className='upload-result success';setTimeout(()=>window.location.reload(),900);}}catch(x){{out.textContent=x.message;out.className='upload-result error';}}}}));
{northstar_panels.SCRIPT}
{application_agent_ui.SCRIPT}
{mobile_ui.SCRIPT}
</script></body></html>"""


def render_connect(nonce, exchange=False):
    exchange_script = """
const token=location.hash.slice(1);
if(token){
  history.replaceState(null,'','/connect');
  const status=document.getElementById('connect-status');
  status.textContent='Signing in...';
  fetch('/api/session',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token})})
    .then(r=>{if(!r.ok)throw new Error('Sign-in did not complete. Create a new sign-in link.');location.replace('/');})
    .catch(e=>{status.textContent=e.message;});
}
""" if exchange else ""
    script = f'<script nonce="{escape(nonce)}">{pwa.REGISTRATION_SCRIPT}{mobile_ui.PAIRING_SCRIPT}{exchange_script}</script>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">{pwa.VIEWPORT}
{pwa.HEAD_TAGS}<title>Northstar sign-in</title>
<style>{northstar_ui.SIGN_IN_STYLE}{mobile_ui.SIGN_IN_STYLE}</style></head><body>
<main class="sign-in"><span class="brand-mark" aria-hidden="true"></span><h1>Northstar Job Search</h1>
<p id="connect-status" role="status">Open <strong>Northstar Job Search</strong> from the mini PC's Windows desktop to sign in without a password.</p>
{mobile_ui.PAIRING_FORM}
<p class="footnote">This browser remembers your sign-in for {dashboard_auth.SESSION_DAYS} days.</p></main>{script}</body></html>"""


def sign_in_link(sessions, host=None):
    if host:
        return f"https://{host}/connect#{sessions.issue_link()}"
    return f"http://localhost:{PORT}/connect#{sessions.issue_link()}"


def windows_command(command):
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                   check=True, timeout=15)


def keep_wsl_available():
    lock_path = str(KEEPALIVE).replace("'", "''")
    windows_command(
        "$wsl = Join-Path $env:WINDIR 'System32\\wsl.exe'; "
        "Start-Process -ErrorAction Stop -WindowStyle Hidden -FilePath $wsl "
        f'-ArgumentList \'-d Ubuntu --exec /usr/bin/flock -n "{lock_path}" /usr/bin/sleep infinity\''
    )


def open_windows_browser(sessions):
    subprocess.run(["systemctl", "--user", "start", "ed-private-job-dashboard.service"],
                   check=True, timeout=15)
    for _ in range(20):
        connection = HTTPConnection(HOST, PORT, timeout=0.5)
        try:
            connection.request("GET", "/connect")
            response = connection.getresponse()
            if response.status == 200 and b"<title>Northstar sign-in</title>" in response.read():
                break
        except (OSError, HTTPException):
            pass
        finally:
            connection.close()
        time.sleep(0.25)
    else:
        raise RuntimeError("Northstar did not start listening on loopback.")
    keep_wsl_available()
    windows_command(f"Start-Process -ErrorAction Stop -FilePath '{sign_in_link(sessions)}'")


def validate_docx(data):
    if not data or len(data) > MAX_RESUME_UPLOAD:
        raise ValueError("DOCX uploads must be between 1 byte and 10 MiB.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if len(entries) > 256 or sum(entry.file_size for entry in entries) > 64 * 1024 * 1024:
                raise ValueError("The DOCX package exceeds safe archive limits.")
            if any(
                name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/")
                or "vbaproject.bin" in name.casefold()
                for name in names
            ):
                raise ValueError("The DOCX contains an unsafe path or macro payload.")
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise ValueError("The file is not a Word DOCX document.")
            content_types = ElementTree.fromstring(archive.read("[Content_Types].xml"))
            document = ElementTree.fromstring(archive.read("word/document.xml"))
            if not content_types.tag.endswith("Types") or not document.tag.endswith("}document"):
                raise ValueError("The Word document package has an invalid structure.")
    except zipfile.BadZipFile as exc:
        raise ValueError("The uploaded file is not a valid DOCX package.") from exc
    except ElementTree.ParseError as exc:
        raise ValueError("The DOCX contains invalid document XML.") from exc


def import_resume_docx(slot, data, replace=False):
    if slot not in RESUME_IMPORTS:
        raise ValueError("Select one of the approved resume source slots.")
    validate_docx(data)
    filename, _ = RESUME_IMPORTS[slot]
    if RESUME_DIRECTORY.is_symlink():
        raise ValueError("The resume source directory cannot be a symbolic link.")
    RESUME_DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = RESUME_DIRECTORY / filename
    if target.is_symlink():
        raise ValueError("Refusing to replace a symbolic link.")
    if target.exists() and not replace:
        raise FileExistsError("This source slot already contains a document. Choose Replace to overwrite it.")
    fd, temporary = tempfile.mkstemp(prefix=".resume-import-", dir=RESUME_DIRECTORY)
    try:
        with os.fdopen(fd, "wb") as stream:
            # Python before 3.13 on Windows has no os.fchmod and cannot chmod a descriptor; the path is this private temporary file.
            os.chmod(stream.fileno() if os.chmod in os.supports_fd else temporary, 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            if target.exists() and not target.is_file():
                raise ValueError("The existing source slot is not a regular file.")
            os.replace(temporary, target)
        else:
            os.link(temporary, target)
        os.chmod(target, 0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return filename


def confirmed_application_keys():
    """Requisitions you have confirmed as applied, from the ledger and your 'I already applied' reviews."""
    ledger = applied_jobs.read_json(applied_jobs.LEDGER, {"confirmed": []})
    reviews = applied_jobs.read_json(job_product.REVIEWS, {})
    return applied_jobs.recorded_keys(ledger) | {
        key for key, review in reviews.items() if applied_jobs.review_confirms_application(review)}


def record_history_application(latest, key, reason):
    """Mirror a confirmed history review into the lifecycle record; returns a warning when that fails."""
    try:
        lifecycle_sync.ensure_tracked(saved_job(latest, key), NORTHSTAR_DB)
        lifecycle_sync.record_applied(key, reason=reason, db=NORTHSTAR_DB)
    except (lifecycle.LifecycleError, LookupError, OSError, sqlite3.Error) as exc:
        print(f"Lifecycle could not record the application: {type(exc).__name__}: {exc}", file=sys.stderr)
        return ("The application review was saved, but the lifecycle record could not be updated. "
                "Check application history.")
    return ""


def saved_job(latest, key):
    with latest.open(encoding="utf-8") as stream:
        job = next((row for row in json.load(stream)["jobs"] if row.get("job_key") == key), None)
    if job is None:
        raise LookupError("That posting is not in the latest saved search.")
    return job


def second_opinion(latest, key, with_evidence):
    try:
        job = saved_job(latest, key)
    except LookupError:
        return None, None
    return job, escalation.build_packet(job, job_product.fit_context()[1] if with_evidence else ())


def application_payload(key, latest, db=None, message=""):
    if not isinstance(key, str) or not key:
        raise ValueError("Select one posting.")
    db = db or NORTHSTAR_DB
    if lifecycle.get_application(db, key) is None:
        lifecycle_sync.ensure_tracked(saved_job(latest, key), db)
    allowed, reason = lifecycle.can_apply(db, key, confirmed_application_keys())
    return {
        "application": lifecycle.get_application(db, key), "history": lifecycle.history(db, key),
        "feedback": lifecycle.feedback_history(db, key, limit=20),
        "can_apply": {"allowed": allowed, "reason": reason}, "message": message,
        "labels": {"feedback": list(lifecycle.FEEDBACK_LABELS), "interview_kinds": list(lifecycle.INTERVIEW_KINDS)},
    }


def date_only(value):
    if value in (None, ""):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    except (TypeError, ValueError):
        raise ValueError("Choose a valid date.") from None


def local_datetime(value):
    try:
        moment = datetime.fromisoformat(value.strip())
    except (AttributeError, ValueError):
        raise ValueError("Choose the interview date and time.") from None
    return (moment if moment.tzinfo else moment.replace(tzinfo=LOCAL_ZONE)).isoformat()


def apply_lifecycle_action(data, latest, db=None):
    """Run one explicit user action from the application panel and return the refreshed state."""
    if not isinstance(data, dict):
        raise ValueError("Expected one lifecycle action.")
    db = db or NORTHSTAR_DB
    key, action = data.get("job_key"), data.get("action")
    current = application_payload(key, latest, db)
    note = data.get("reason") if isinstance(data.get("reason"), str) else ""
    message = ""
    if action == "applied":
        if not current["can_apply"]["allowed"]:
            raise lifecycle.TransitionNotAllowed(current["can_apply"]["reason"])
        occurred = date_only(data.get("date"))
        warning = ""
        try:
            job_recheck.update_job(key, "applied", note.strip()[:600], latest=latest)
        except ValueError as exc:
            warning = f" Screening could not mark this posting itself: {exc}"
        lifecycle_sync.record_applied(key, reason=note or "You confirmed that you applied.", occurred_at=occurred, db=db)
        message = "Recorded as applied. Northstar will not recommend this requisition again." + warning
    elif action == "status":
        status = data.get("status")
        if status == "Applied":
            raise ValueError("Use “I applied to this job” to record an application.")
        lifecycle.set_status(db, key, status, actor="user", source="dashboard", reason=note,
                             occurred_at=date_only(data.get("date")))
        message = f"Status is now {status}."
    elif action == "update":
        fields = data.get("fields")
        if not isinstance(fields, dict) or not fields or set(fields) - set(USER_DETAIL_FIELDS):
            raise ValueError("Only notes, recruiter details and the outcome can be edited here.")
        lifecycle.update_application(db, key, **fields)
        message = "Details saved."
    elif action == "add_interview":
        lifecycle.add_interview(db, key, local_datetime(data.get("scheduled_for")), data.get("kind", "other"),
                                data.get("note", ""))
        message = "Interview recorded."
    elif action == "cancel_interview":
        if not any(item["id"] == data.get("interview_id") for item in current["application"]["interviews"]):
            raise LookupError("That interview does not belong to this posting.")
        lifecycle.cancel_interview(db, data["interview_id"])
        message = "Interview cancelled; it stays in the record."
    elif action == "feedback":
        lifecycle.add_feedback(db, key, data.get("label"), data.get("note", ""), actor="user", source="dashboard")
        message = "Feedback recorded for scoring calibration."
    else:
        raise ValueError("Choose a supported application action.")
    return application_payload(key, latest, db, message)


def profile_payload(path=None):
    profile = candidate_profile.load(path or PROFILE_PATH)
    return {"profile": profile, "fields": candidate_profile.describe(),
            "fingerprint": candidate_profile.fingerprint(profile)}


def rescore_saved_postings(latest):
    try:
        report = job_product.rescreen_saved(latest=latest)
        return f" {len(report.get('jobs', []))} saved postings were re-scored."
    except FileNotFoundError:
        return ""
    except RuntimeError:
        return " A search is running, so the saved postings will be re-scored by the next cycle."


def save_profile(data, latest, path=None):
    profile = data.get("profile") if isinstance(data, dict) else None
    clean = candidate_profile.save(profile, path or PROFILE_PATH)
    return {"message": "Profile saved." + rescore_saved_postings(latest),
            "fingerprint": candidate_profile.fingerprint(clean)}


def panel_extras(report, db=None):
    """Server-rendered operations, pipeline and analytics; each panel degrades on its own."""
    db = db or NORTHSTAR_DB
    guarded = (OSError, sqlite3.Error, ValueError, RuntimeError, KeyError, TypeError)
    extras = {}
    operations = source_watermarks.guarded(source_watermarks.operations_summary, db=db,
                                           default={"unavailable": True})
    try:
        health = local_inference.health(db)
    except guarded as exc:
        print(f"Inference health unavailable: {type(exc).__name__}", file=sys.stderr)
        health = None
    metrics = source_watermarks.guarded(discovery_metrics.summary, db=db, default=None)
    extras["operations"] = northstar_panels.render_operations(
        operations, health, source_watermarks.guarded(discovery_metrics.run_health, 24, db=db, default=[]),
        report.get("source_coverage") if isinstance(report, dict) else None,
        (metrics or {}).get("sources"))
    extras["run_alert"] = northstar_panels.render_run_alert(operations)
    try:
        extras["pipeline"] = northstar_panels.render_pipeline(
            lifecycle.list_applications(db, limit=500), career_analytics.funnel(db))
    except guarded as exc:
        print(f"Pipeline unavailable: {type(exc).__name__}", file=sys.stderr)
        extras["pipeline"] = northstar_panels.render_pipeline([], {})
    try:
        proposal = feedback_loop.proposal(db)
    except guarded:
        proposal = None
    try:
        extras["analytics"] = northstar_panels.render_analytics(
            career_analytics.career_analytics(db, jobs_report=report), proposal)
    except guarded as exc:
        print(f"Analytics unavailable: {type(exc).__name__}", file=sys.stderr)
        extras["analytics"] = northstar_panels.render_analytics(None)
    extras["discovery"] = discovery_panel(report, db)
    extras["platforms"] = platform_panels.render_platforms(report.get("platform_sources", []))
    return extras


def discovery_panel(report, db):
    """The Discovery panel from the saved report, with run-over-run context from the metrics history when available."""
    discovery = report.get("discovery") if isinstance(report, dict) else None
    metrics = discovery.get("metrics") if isinstance(discovery, dict) else None
    started = report.get("started_at") if isinstance(report, dict) else None
    previous = (source_watermarks.guarded(discovery_metrics.previous, started, db=db)
                if metrics and isinstance(started, str) else None)
    runs = source_watermarks.guarded(discovery_metrics.history, 8, db=db, default=[])
    try:
        panel = northstar_panels.render_discovery(metrics, previous, runs)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        print(f"Discovery panel unavailable: {type(exc).__name__}", file=sys.stderr)
        panel = northstar_panels.render_discovery(None)
    return panel + northstar_panels.render_employer_discovery(
        discovery.get("employer_discovery") if isinstance(discovery, dict) else None)


def handler_for(sessions, latest=job_product.LATEST, access=None):
    csrf_token = secrets.token_urlsafe(32)
    used_email_reviews = {}
    email_review_lock = Lock()
    rendered = {}  # evidence fragments of the most recently served page, for /job-evidence
    # Loopback only unless the owner configured trusted private hosts (see private_access.py).
    policy = access if access is not None else private_access.load(ROOT)

    def sign_email_review(browser, digest, expiry, review_id):
        return hmac.new(csrf_token.encode("ascii"), f"email:{browser}:{digest}:{expiry}:{review_id}".encode("ascii"),
                        "sha256").hexdigest()

    class Handler(BaseHTTPRequestHandler):
        server_version = "PrivateJobSearch"
        sys_version = ""
        access = None

        def log_message(self, format, *args):
            pass

        def finish(self):
            super().finish()
            self.linger()

        def linger(self):
            """Let a client that is still sending a rejected request body finish before the socket closes.

            Rejections (401, 403, 413, 415, bad Host) are sent before the body is read. Closing with unread
            input makes the operating system reset the connection, and a reset can discard the response the
            client has not read yet, so the caller saw a network error (WinError 10053 on Windows) instead of
            the rejection. Bounded by LINGER_SECONDS and LINGER_BYTES.
            """
            headers = getattr(self, "headers", None)
            if headers is None or (headers.get("Content-Length", "0").strip() in ("", "0")
                                   and not headers.get("Transfer-Encoding")):
                return
            try:
                self.connection.shutdown(socket.SHUT_WR)
                deadline = time.monotonic() + LINGER_SECONDS
                remaining = LINGER_BYTES
                while remaining > 0:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self.connection.settimeout(left)
                    chunk = self.connection.recv(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass

        def respond(self, code, body, extra_headers=(), content_type="text/html; charset=utf-8", nonce="",
                    cache="no-store", compress=False):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            # Only for pages that echo no request input; the SameSite=Strict cookie also blocks cross-site probing.
            packed = compress and "gzip" in (self.headers.get("Accept-Encoding") or "")
            if packed:
                data = gzip.compress(data, 5)
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            if compress:
                self.send_header("Vary", "Accept-Encoding")
            if packed:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; manifest-src 'self'; worker-src 'self'; "
                + (f"script-src 'nonce-{nonce}'; " if nonce else "")
                + "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
            )
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
            if self.access is not None and self.access.private:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            for name, value in extra_headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def respond_json(self, code, value, extra_headers=()):
            self.respond(code, json.dumps(value, ensure_ascii=True),
                         extra_headers,
                         content_type="application/json; charset=utf-8")

        def valid_host(self):
            self.access = policy.check(self.headers, PORT)
            return self.access.allowed

        def load_cycle(self):
            try:
                with CYCLE_STATUS.open(encoding="utf-8") as stream:
                    return json.load(stream)
            except FileNotFoundError:
                return {"status": "unknown", "stages": []}

        def browser_token(self):
            return dashboard_auth.read_cookie(self.headers.get("Cookie", ""))

        def email_preview(self, nonce):
            try:
                markdown, digest = report_email.preview(ROOT / report_email.GUIDE_NAME)
                blocked = report_email.current_status(digest)
            except (OSError, ValueError) as exc:
                print(f"Gmail preview unavailable: {type(exc).__name__}", file=sys.stderr)
                self.respond(503, "The saved system guide or send status could not be read.")
                return
            expiry = int(time.time()) + EMAIL_REVIEW_SECONDS
            review_id = secrets.token_hex(16)
            signature = sign_email_review(self.browser_token(), digest, expiry, review_id)
            approval = json.dumps({"digest": digest, "expiry": expiry, "review_id": review_id,
                                   "signature": signature, "approve": True})
            setup = ""
            if not report_email.SEND_TOKEN.is_file():
                setup = ('<p>To connect, run this once in Ubuntu on the mini PC and open the URL it prints '
                         'in the mini-PC browser. Choose the same Gmail account used by Northstar and explicitly '
                         'allow Gmail sending. This does not approve any message.</p>'
                         '<p><code>cd ~/job-search-agent &amp;&amp; .gmail-venv/bin/python report_email.py --authorize</code></p>')
            action = (f'<p>{escape(blocked)}</p>{setup}' if blocked else
                      '<button id="approve" type="button">Approve and send this guide once</button>')
            controls = f"""
<p><a href="/">Back to Search desk</a> · <a href="/system-guide">Download Markdown</a></p>
<h1>Review Gmail message</h1>
<p><strong>From and to:</strong> your connected Gmail account (self-send only).<br>
<strong>Subject:</strong> {escape(report_email.SUBJECT)}<br>
<strong>Attachment:</strong> {escape(report_email.GUIDE_NAME)}</p>
<p>Neither agents nor the schedule can send email. Only this exact reviewed guide is eligible.</p>
{action}<p id="result" role="status"></p>
<script nonce="{escape(nonce)}">
document.getElementById('approve')?.addEventListener('click',async (event)=>{{
 const button=event.currentTarget; const out=document.getElementById('result');
 button.disabled=true; out.textContent='Contacting Gmail…';
 try {{
  const r=await fetch('/api/email',{{method:'POST',headers:{{'Content-Type':'application/json',
    'X-CSRF-Token':'{csrf_token}'}},body:JSON.stringify({approval})}});
  const next=await r.json(); out.textContent=next.message||next.error;
 }} catch {{out.textContent='Send response unavailable. Check Gmail Sent and reload this page before taking further action.';}}
}});
</script>
<hr><h2>Message preview</h2>"""
            preview = report_email.report_html(markdown, controls).replace(
                "</head>", f"<style>{northstar_ui.EMAIL_PREVIEW_STYLE}</style></head>", 1
            )
            self.respond(200, preview, nonce=nonce)

        def approve_email(self):
            if self.headers.get_content_type() != "application/json":
                self.respond_json(415, {"error": "JSON is required."})
                return
            try:
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                if not isinstance(data, dict):
                    raise ValueError("Expected one Gmail approval.")
                digest, expiry, signature = data.get("digest"), data.get("expiry"), data.get("signature")
                review_id = data.get("review_id")
                if (data.get("approve") is not True or not isinstance(digest, str)
                        or not re.fullmatch(r"[a-f0-9]{64}", digest) or type(expiry) is not int
                        or not 0 < expiry - int(time.time()) <= EMAIL_REVIEW_SECONDS
                        or not isinstance(review_id, str) or not re.fullmatch(r"[a-f0-9]{32}", review_id)
                        or not isinstance(signature, str) or not re.fullmatch(r"[a-f0-9]{64}", signature)
                        or not hmac.compare_digest(signature,
                                                   sign_email_review(self.browser_token(), digest, expiry, review_id))):
                    raise ValueError("Review the exact guide in this browser before approving a send.")
                path = ROOT / report_email.GUIDE_NAME
                if report_email.preview(path)[1] != digest:
                    raise ValueError("The guide changed. Review the new version before approving a send.")
                if blocked := report_email.current_status(digest):
                    self.respond_json(409, {"error": blocked})
                    return
                with email_review_lock:
                    now = int(time.time())
                    for old in [key for key, timestamp in used_email_reviews.items() if timestamp <= now]:
                        del used_email_reviews[old]
                    if review_id in used_email_reviews or expiry <= now:
                        raise ValueError("This approval expired or was already used. Review the guide again.")
                    used_email_reviews[review_id] = expiry
                result = subprocess.run(
                    [sys.executable, str(ROOT / "report_email.py"), "--send", str(path), "--approve-sha256", digest],
                    capture_output=True, text=True, timeout=90, check=False,
                )
                if result.returncode:
                    message = report_email.current_status(digest) or (
                        "Gmail send did not complete. Verify send permission and that no Gmail scan is active."
                    )
                    self.respond_json(409, {"error": message})
                else:
                    self.respond_json(200, {"message": "Gmail accepted the message to your connected account."})
            except ValueError as exc:
                self.respond_json(400, {"error": str(exc)})
            except (OSError, subprocess.TimeoutExpired) as exc:
                print(f"Gmail approval operation failed: {type(exc).__name__}", file=sys.stderr)
                self.respond_json(503, {"error": "Send could not be confirmed. Check Gmail Sent before taking further action."})

        def valid_post(self, path):
            if self.headers.get("Origin") != self.access.origin:
                self.respond_json(403, {"error": "Cross-origin request rejected."})
                return False
            if path != "/api/session":
                if not sessions.authorized(self.browser_token()):
                    self.respond_json(401, {"error": "Session ended. Open the Northstar shortcut to sign in."})
                    return False
                token = self.headers.get("X-CSRF-Token", "")
                if not hmac.compare_digest(token.encode("utf-8"), csrf_token.encode("utf-8")):
                    self.respond_json(403, {"error": "Request verification failed. Reload the app and retry."})
                    return False
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            limit = (MAX_RESUME_UPLOAD if path.startswith("/api/resumes/") else
                     application_agent_ui.MAX_POST if path == "/api/application-agent" else
                     MAX_PROFILE_POST if path == "/api/profile" else
                     128 * 1024 if path == "/api/results" else
                     16 * 1024 if path == "/api/history-bulk" else
                     64 * 1024 if path == "/api/second-opinion" else
                     MAX_LIFECYCLE_POST if path == "/api/lifecycle" else
                     256 if path == "/api/session" else 4096)
            if not 0 <= length <= limit:
                self.respond_json(413, {"error": "Request size is invalid."})
                return False
            return True

        def do_GET(self):
            if not self.valid_host():
                self.respond(self.access.status, self.access.message)
                return
            path = urlsplit(self.path).path
            if public := pwa.public_asset(path):
                self.respond(200, public.body, content_type=public.content_type, cache=public.cache_control)
                return
            nonce = secrets.token_urlsafe(24)
            if path == "/connect":
                self.respond(200, render_connect(nonce, exchange=True), nonce=nonce)
                return
            try:
                signed_in = sessions.authorized(self.browser_token())
            except sqlite3.Error as exc:
                print(f"Dashboard could not read the browser session: {exc}", file=sys.stderr)
                self.respond(503, "Browser session unavailable.")
                return
            if not signed_in:
                if path == "/":
                    self.respond(200, render_connect(nonce), nonce=nonce)
                else:
                    self.respond_json(401, {"error": "Open the Northstar shortcut to sign in."})
                return
            if path == "/email-preview":
                self.email_preview(nonce)
                return
            if path == "/label":
                key = parse_qs(urlsplit(self.path).query).get("key", [""])[0]
                self.respond(200, label_review.render(latest.parent / "eval", nonce, csrf_token, key), nonce=nonce)
                return
            if path == "/system-guide":
                try:
                    markdown, _ = report_email.preview(ROOT / report_email.GUIDE_NAME)
                    self.respond(200, markdown,
                                 [("Content-Disposition", f'attachment; filename="{report_email.GUIDE_NAME}"')],
                                 "text/markdown; charset=utf-8")
                except (OSError, ValueError) as exc:
                    print(f"System guide unavailable: {type(exc).__name__}", file=sys.stderr)
                    self.respond(503, "No readable system guide is available.")
                return
            if path == "/report":
                try:
                    body = latest.with_suffix(".md").read_text(encoding="utf-8")
                    self.respond(
                        200, body, [("Content-Disposition", 'attachment; filename="latest-search.md"')],
                        "text/markdown; charset=utf-8",
                    )
                except FileNotFoundError:
                    self.respond(503, "No readable report is available yet.")
                except OSError as exc:
                    print(f"Dashboard could not load Markdown report: {type(exc).__name__}: {exc}",
                          file=sys.stderr)
                    self.respond(500, "Could not load the saved Markdown report.")
                return
            if path == "/second-opinion":
                query = parse_qs(urlsplit(self.path).query)
                key, with_evidence = query.get("job", [""])[0], query.get("evidence", [""])[0] == "1"
                try:
                    job, packet = second_opinion(latest, key, with_evidence)
                    self.respond(200, escalation.render(job, packet, nonce, csrf_token, with_evidence), nonce=nonce)
                except (OSError, ValueError, KeyError) as exc:
                    print(f"Dashboard could not prepare a second opinion: {type(exc).__name__}", file=sys.stderr)
                    self.respond(503, "The saved evidence could not be loaded.")
                return
            if path == "/resume-brief":
                key = parse_qs(urlsplit(self.path).query).get("id", [""])[0]
                try:
                    with latest.open(encoding="utf-8") as stream:
                        report = json.load(stream)
                    job = next((row for row in report["jobs"] if row.get("job_key") == key), None)
                    if not job:
                        self.respond(404, "That posting is not in the latest saved search.")
                    else:
                        self.respond(200, resume_brief.build(job, resume_engine.profile_family_tracks(PROFILE_PATH)),
                                     [("Content-Disposition", 'attachment; filename="northstar-tailoring-brief.md"')],
                                     "text/markdown; charset=utf-8")
                except (OSError, ValueError, KeyError) as exc:
                    print(f"Dashboard could not build the tailoring brief: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond(503, "The saved evidence could not be loaded.")
                return
            if path in ("/resume-file", "/resume-compare"):
                query = parse_qs(urlsplit(self.path).query)
                key = query.get("job_key", [""])[0]
                kind = "audit" if path == "/resume-compare" else query.get("kind", ["docx"])[0]
                try:
                    version = int(query.get("version", ["0"])[0])
                    file, record = resume_engine.stored_file(key, version, kind)
                    if kind == "audit":
                        audit = json.loads(file.read_text(encoding="utf-8"))
                        self.respond(200, render_resume_compare(audit, record), nonce=nonce)
                    else:
                        types = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                 "pdf": "application/pdf"}
                        self.respond(200, file.read_bytes(),
                                     [("Content-Disposition", f'attachment; filename="{file.name}"')], types[kind])
                except (ValueError, LookupError):
                    self.respond(404, "That résumé version or file does not exist.")
                except (OSError, sqlite3.Error) as exc:
                    print(f"Résumé file unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond(503, "The résumé file could not be read.")
                return
            if path == "/api/status":
                try:
                    service = subprocess.run(
                        ["systemctl", "--user", "show", "ed-private-job-search.service",
                         "--property=ActiveState", "--property=SubState", "--property=Result"],
                        capture_output=True, text=True, timeout=4, check=False,
                    )
                    timer = subprocess.run(
                        ["systemctl", "--user", "show", "ed-private-job-search.timer",
                         "--property=ActiveState", "--property=SubState", "--property=NextElapseUSecRealtime"],
                        capture_output=True, text=True, timeout=4, check=False,
                    )
                    if service.returncode or timer.returncode:
                        self.respond_json(503, {"error": "Could not read the job-search schedule status."})
                        return
                    self.respond_json(200, {"service": service.stdout.strip(),
                                            "timer": timer.stdout.strip(), "cycle": self.load_cycle()})
                except (OSError, subprocess.TimeoutExpired) as exc:
                    self.respond_json(503, {"error": f"Could not read agent status: {type(exc).__name__}."})
                return
            if path == "/api/application":
                key = parse_qs(urlsplit(self.path).query).get("job_key", [""])[0]
                try:
                    self.respond_json(200, application_payload(key, latest))
                except (lifecycle.LifecycleError, ValueError) as exc:
                    self.respond_json(400, {"error": str(exc)})
                except LookupError as exc:
                    self.respond_json(404, {"error": str(exc)})
                except (OSError, sqlite3.Error, KeyError) as exc:
                    print(f"Application record unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond_json(503, {"error": "The application record could not be read."})
                return
            if path == "/job-evidence":
                key = parse_qs(urlsplit(self.path).query).get("job_key", [""])[0]
                fragment = rendered.get("evidence", {}).get(key)
                if fragment is None:
                    self.respond(404, "Reload the page to see this posting.")
                else:
                    self.respond(200, fragment, nonce=nonce)
                return
            if path == "/fit-detail":
                key = parse_qs(urlsplit(self.path).query).get("job_key", [""])[0]
                try:
                    if not key or len(key) > 300:
                        raise ValueError("Select one posting.")
                    job = saved_job(latest, key)
                    if not isinstance(job.get("fit"), dict):
                        raise LookupError("No fit score has been computed for this posting yet.")
                    self.respond(200, northstar_panels.fit_breakdown(job), nonce=nonce)
                except ValueError as exc:
                    self.respond(400, escape(str(exc)))
                except LookupError as exc:
                    self.respond(404, escape(str(exc)))
                except (OSError, KeyError) as exc:
                    print(f"Fit breakdown unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond(503, "The score breakdown could not be read.")
                return
            if path == "/api/profile":
                try:
                    self.respond_json(200, profile_payload())
                except (candidate_profile.ProfileError, OSError) as exc:
                    print(f"Candidate profile unavailable: {type(exc).__name__}", file=sys.stderr)
                    self.respond_json(503, {"error": "The saved candidate profile could not be read."})
                return
            if path == "/api/application-agent":
                try:
                    self.respond_json(200, application_agent_ui.payload(
                        NORTHSTAR_DB, latest=latest, directory=RESUME_DIRECTORY, profile_path=PROFILE_PATH,
                        result_report=job_results.result_report, confirmed_keys=confirmed_application_keys()))
                except (ValueError, OSError, sqlite3.Error) as exc:
                    print(f"Application queue unavailable: {type(exc).__name__}", file=sys.stderr)
                    self.respond_json(503, {"error": "The local application queue could not be read."})
                return
            if path == "/application-agent-resume":
                query = parse_qs(urlsplit(self.path).query)
                try:
                    draft_id = query.get("id", [""])[0]
                    revision = int(query.get("revision", ["0"])[0])
                    resume, _ = application_agent.stored_resume(NORTHSTAR_DB, draft_id, revision)
                    self.respond(200, resume, (("Content-Disposition",
                                               f'attachment; filename="application-{draft_id}-r{revision}.docx"'),),
                                 content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                except ValueError as exc:
                    self.respond_json(400, {"error": str(exc)})
                except (OSError, sqlite3.Error) as exc:
                    print(f"Application resume snapshot unavailable: {type(exc).__name__}", file=sys.stderr)
                    self.respond_json(503, {"error": "The immutable resume snapshot could not be read."})
                return
            if path == "/api/chat":
                try:
                    self.respond_json(200, {"history": chat_agent.read_history()})
                except (OSError, ValueError) as exc:
                    self.respond_json(500, {"error": f"Could not read chat history: {type(exc).__name__}."})
                return
            if path != "/":
                self.respond(404, "Not found.")
                return
            try:
                with latest.open(encoding="utf-8") as handle:
                    report = json.load(handle)
                watchlist = applied_jobs.read_json(WATCHLIST, {})
                displayed = job_results.result_report(report, NORTHSTAR_DB, confirmed_application_keys())
                extras = panel_extras(report)
                extras["history_receipts"] = history_review.page_receipts(displayed["jobs"])
                extras["eval_link"] = label_review.nav_link(latest.parent / "eval")
                evidence = {}
                page = render(displayed, self.load_cycle(), csrf_token, chat_agent.read_history(), nonce, watchlist,
                              resume_engine.dashboard_state(), extras, deferred=evidence)
                rendered["evidence"] = evidence
                self.respond(200, page, nonce=nonce, compress=True)
            except FileNotFoundError:
                self.respond(503, "No completed search is available yet.")
            except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
                print(f"Dashboard could not load report: {type(exc).__name__}: {exc}", file=sys.stderr)
                self.respond(500, "Could not load the saved search report.")

        def do_POST(self):
            if not self.valid_host():
                self.respond(self.access.status, self.access.message)
                return
            path = urlsplit(self.path).path
            try:
                if not self.valid_post(path):
                    return
                if path == "/api/session":
                    if self.headers.get_content_type() != "application/json":
                        self.respond_json(415, {"error": "JSON is required."})
                        return
                    try:
                        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    except (ValueError, UnicodeError):
                        self.respond_json(400, {"error": "Invalid sign-in request."})
                        return
                    token = sessions.redeem_link(
                        payload.get("token") if isinstance(payload, dict) else None, self.browser_token()
                    )
                    if token is None:
                        self.respond_json(401, {"error": "This link expired or was already used. Reopen the shortcut."})
                        return
                    self.respond_json(201, {"signed_in": True},
                                      [("Set-Cookie", dashboard_auth.session_cookie(token))])
                    return
                if path == "/api/sign-out":
                    sessions.sign_out(self.browser_token())
                    self.respond(204, "", [("Set-Cookie", dashboard_auth.session_cookie(max_age=0))])
                    return
            except sqlite3.Error as exc:
                print(f"Dashboard could not update the browser session: {exc}", file=sys.stderr)
                self.respond_json(503, {"error": "Browser session unavailable."})
                return
            if path == "/api/email":
                self.approve_email()
                return
            if path == "/api/results":
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    with latest.open(encoding="utf-8") as stream:
                        job_results.observe_report(json.load(stream), NORTHSTAR_DB)
                    result = job_results.manage(data, NORTHSTAR_DB)
                    with job_results.session(NORTHSTAR_DB) as connection:
                        updates = [{name: row[name] for name in
                                    ("result_key", "visibility", "reason", "revision", "reconsidered")}
                                   for row in job_results.rows(connection)]
                    self.respond_json(200, {**result, "results": updates})
                except job_results.ResultConflict as exc:
                    self.respond_json(409, {"error": str(exc)})
                except (ValueError, UnicodeError) as exc:
                    self.respond_json(400, {"error": str(exc)})
                except LookupError as exc:
                    self.respond_json(404, {"error": str(exc)})
                except (OSError, sqlite3.Error, KeyError) as exc:
                    print(f"Result management unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond_json(503, {"error": "Result state could not be saved. Reload before retrying."})
                return
            if path == "/api/watchlist":
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    if not isinstance(data, dict):
                        raise ValueError("Expected one watchlist change.")
                    update_watchlist(latest, data.get("key"), data.get("saved"), WATCHLIST)
                    self.respond_json(200, {"saved": data["saved"]})
                except ValueError as exc:
                    self.respond_json(400, {"error": str(exc)})
                except LookupError as exc:
                    self.respond_json(404, {"error": str(exc)})
                except RuntimeError:
                    self.respond_json(409, {"error": "The watchlist is being updated. Try again."})
                except OSError as exc:
                    print(f"Watchlist unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond_json(503, {"error": "Could not save the watchlist locally."})
                return
            if path == "/api/run":
                try:
                    result = subprocess.run(
                        ["systemctl", "--user", "start", "--no-block", "ed-private-job-search.service"],
                        capture_output=True, text=True, timeout=5, check=False,
                    )
                    if result.returncode:
                        self.respond_json(503, {"error": "The search cycle could not be started."})
                    else:
                        self.respond_json(202, {"message": "Search cycle queued. Agent status will update as it runs."})
                except (OSError, subprocess.TimeoutExpired) as exc:
                    self.respond_json(503, {"error": f"Could not start search cycle: {type(exc).__name__}."})
                return
            if path == "/api/resume-generate":
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    key = data.get("job_key") if isinstance(data, dict) else None
                    if not isinstance(key, str) or not key:
                        raise ValueError("Select one posting.")
                    with latest.open(encoding="utf-8") as stream:
                        job = next((row for row in json.load(stream)["jobs"] if row.get("job_key") == key), None)
                    if job is None:
                        raise LookupError("That posting is not in the latest saved search.")
                    result = resume_engine.generate(job, family_tracks=resume_engine.profile_family_tracks(PROFILE_PATH))
                    status = result["status"]
                    if status in ("needs_input", "needs_master"):
                        self.respond_json(409, {"error": result["message"]})
                    elif status == "failed_validation":
                        self.respond_json(409, {"error": "The résumé failed validation and was not offered: "
                                                         + " ".join(result["problems"])})
                    else:
                        try:
                            lifecycle_sync.resume_generated(job, result, NORTHSTAR_DB)
                        except (lifecycle.LifecycleError, OSError, sqlite3.Error, KeyError) as exc:
                            print(f"Lifecycle could not record the résumé: {type(exc).__name__}: {exc}", file=sys.stderr)
                        note = ("two pages verified" if status == "ready_for_review"
                                else "saved, but the page count could not be verified here")
                        self.respond_json(200, {**{k: result[k] for k in ("status", "version", "track")},
                                                "message": f"Résumé v{result['version']} ({result['track']}) created: {note}."})
                except (ValueError, resume_engine.EngineError) as exc:
                    self.respond_json(400, {"error": str(exc)})
                except LookupError as exc:
                    self.respond_json(404, {"error": str(exc)})
                except (OSError, sqlite3.Error, subprocess.SubprocessError, RuntimeError) as exc:
                    print(f"Résumé generation failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond_json(503, {"error": "The résumé could not be generated locally."})
                return
            if path.startswith("/api/resumes/"):
                slot = path.removeprefix("/api/resumes/")
                if self.headers.get_content_type() != "application/octet-stream":
                    self.respond_json(415, {"error": "Upload one DOCX file from the browser file picker."})
                    return
                try:
                    filename = import_resume_docx(
                        slot, self.rfile.read(int(self.headers.get("Content-Length", "0"))),
                        replace=self.headers.get("X-Resume-Replace") == "1",
                    )
                    try:
                        job_product.refresh_saved_resume_evidence()
                        message = f"{filename} saved privately; current job comparisons were refreshed."
                        status = 201
                    except FileNotFoundError:
                        message = f"{filename} saved privately; comparisons will appear after the next search."
                        status = 201
                    except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError,
                            zipfile.BadZipFile, ElementTree.ParseError) as exc:
                        print(f"Resume comparison refresh failed: {type(exc).__name__}: {exc}",
                              file=sys.stderr)
                        message = f"{filename} saved privately; comparison refresh is deferred to a later cycle."
                        status = 202
                    self.respond_json(status, {"message": message})
                except FileExistsError as exc:
                    self.respond_json(409, {"error": str(exc)})
                except (OSError, ValueError) as exc:
                    self.respond_json(400, {"error": str(exc)})
                return
            if path == "/api/application-agent":
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    self.respond_json(200, application_agent_ui.action(
                        data, latest, NORTHSTAR_DB, directory=RESUME_DIRECTORY, profile_path=PROFILE_PATH,
                        confirmed_keys=confirmed_application_keys(), result_report=job_results.result_report))
                except application_agent.AgentError as exc:
                    self.respond_json(409, {"error": str(exc)})
                except (ValueError, TypeError) as exc:
                    self.respond_json(400, {"error": "Invalid application-agent request."})
                except (OSError, sqlite3.Error, RuntimeError) as exc:
                    print(f"Application-agent operation failed: {type(exc).__name__}", file=sys.stderr)
                    self.respond_json(503, {"error": "The application action could not be confirmed. "
                                                   "Reload the queue; never blindly retry a submission."})
                return
            if path in ("/api/lifecycle", "/api/profile", "/api/calibration"):
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    if not isinstance(data, dict):
                        raise ValueError("Expected one JSON object.")
                    if path == "/api/lifecycle":
                        self.respond_json(200, apply_lifecycle_action(data, latest))
                    elif path == "/api/profile":
                        self.respond_json(200, save_profile(data, latest))
                    else:
                        feedback_loop.apply_proposal(data.get("fingerprint"), NORTHSTAR_DB, PROFILE_PATH)
                        self.respond_json(200, {"message": "Calibration applied to your profile."
                                                           + rescore_saved_postings(latest)})
                except candidate_profile.ProfileError as exc:
                    self.respond_json(400, {"error": "The profile was not saved: " + "; ".join(exc.errors[:6]),
                                            "errors": exc.errors})
                except (lifecycle.TransitionNotAllowed, lifecycle.ActorNotAllowed) as exc:
                    self.respond_json(409, {"error": str(exc)})
                except (lifecycle.LifecycleError, ValueError) as exc:
                    self.respond_json(400, {"error": str(exc)})
                except LookupError as exc:
                    self.respond_json(404, {"error": str(exc)})
                except RuntimeError:
                    self.respond_json(409, {"error": "Another search or review is active. Try again when it finishes."})
                except (OSError, sqlite3.Error) as exc:
                    print(f"Dashboard could not complete {path}: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond_json(503, {"error": "The change could not be saved locally."})
                return
            if path == "/api/history-evidence":
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    if not isinstance(data, dict):
                        raise ValueError("Expected one saved job.")
                    self.respond_json(200, history_review.evidence(
                        data.get("job_key"), latest, job_product.DATABASE, job_product.REVIEWS))
                except ValueError as exc:
                    self.respond_json(400, {"error": str(exc)})
                except (KeyError, TypeError) as exc:
                    print(f"Dashboard could not read application evidence: {type(exc).__name__}", file=sys.stderr)
                    self.respond_json(503, {"error": "Application evidence could not be read locally."})
                except LookupError as exc:
                    self.respond_json(404, {"error": str(exc)})
                except (OSError, sqlite3.Error) as exc:
                    print(f"Dashboard could not read application evidence: {type(exc).__name__}", file=sys.stderr)
                    self.respond_json(503, {"error": "Application evidence could not be read locally."})
                return
            if path == "/api/history-bulk":
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    if not isinstance(data, dict):
                        raise ValueError("Expected one bulk history action.")
                    result = job_recheck.update_jobs(data.get("job_keys"), data.get("action"), latest=latest)
                    if data.get("action") == "applied":
                        for item in result["results"]:
                            if item["saved"] and (warning := record_history_application(
                                    latest, item["job_key"], job_recheck.BULK_NOTES["applied"])):
                                item["message"] = warning
                    self.respond_json(200, result)
                except ValueError as exc:
                    self.respond_json(400, {"error": str(exc)})
                except RuntimeError:
                    self.respond_json(409, {"error": "Another search or review is active. Try again when it finishes."})
                except (OSError, sqlite3.Error) as exc:
                    print(f"Dashboard could not write bulk reviews: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond_json(503, {"error": "Could not save the reviews locally."})
                return
            if path == "/api/review":
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    if not isinstance(data, dict):
                        raise ValueError("Expected one review action.")
                    result = job_recheck.update_job(data.get("job_key"), data.get("action"), data.get("note", ""),
                                                    latest=latest,
                                                    **({"reviewed_evidence": data["reviewed_evidence"]}
                                                       if "reviewed_evidence" in data else {}))
                    if data.get("action") == "applied":
                        reason = (data.get("note") or "").strip() or "You confirmed that you applied."
                        if warning := record_history_application(latest, data["job_key"], reason):
                            result["message"] = warning
                    self.respond_json(200, result)
                except ValueError as exc:
                    self.respond_json(400, {"error": str(exc)})
                except LookupError as exc:
                    self.respond_json(404, {"error": str(exc)})
                except RuntimeError:
                    self.respond_json(409, {"error": "Another search or review is active. Try again when it finishes."})
                except (OSError, sqlite3.Error) as exc:
                    print(f"Dashboard could not write the review: {type(exc).__name__}: {exc}", file=sys.stderr)
                    self.respond_json(503, {"error": "Could not save the review locally."})
                return
            if path == "/api/label":
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    if not isinstance(data, dict):
                        raise ValueError("Expected one label.")
                    self.respond_json(200, label_review.save(latest.parent / "eval", data.get("job_key"),
                                                             data.get("label"), data.get("reason"),
                                                             data.get("notes")))
                except ValueError as exc:
                    self.respond_json(400, {"error": str(exc)})
                except LookupError as exc:
                    self.respond_json(404, {"error": str(exc)})
                except OSError as exc:
                    print(f"Dashboard could not save a label: {type(exc).__name__}", file=sys.stderr)
                    self.respond_json(503, {"error": "The label could not be saved locally."})
                return
            if path == "/api/second-opinion":
                if self.headers.get_content_type() != "application/json":
                    self.respond_json(415, {"error": "JSON is required."})
                    return
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    if (not isinstance(data, dict) or not isinstance(data.get("job_key"), str)
                            or not isinstance(data.get("response"), str) or len(data["response"]) > 20000):
                        raise ValueError("Paste the assistant's reply.")
                    job, packet = second_opinion(latest, data["job_key"], data.get("evidence") is True)
                    if job is None:
                        self.respond_json(404, {"error": "That posting is not in the latest search."})
                        return
                    self.respond_json(200, escalation.check(packet, data["response"]))
                except ValueError as exc:
                    self.respond_json(400, {"error": str(exc)})
                except (OSError, KeyError) as exc:
                    print(f"Dashboard could not check a second opinion: {type(exc).__name__}", file=sys.stderr)
                    self.respond_json(503, {"error": "The saved evidence could not be loaded."})
                return
            if path != "/api/chat":
                self.respond_json(404, {"error": "Not found."})
                return
            if self.headers.get_content_type() != "application/json":
                self.respond_json(415, {"error": "JSON is required."})
                return
            try:
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                question = payload.get("question") if isinstance(payload, dict) else None
                if not isinstance(question, str):
                    raise ValueError("Question must be text.")
                job_key = payload.get("job_key", "")
                if not isinstance(job_key, str):
                    raise ValueError("The selected posting is invalid.")
                with latest.open(encoding="utf-8") as handle:
                    report = json.load(handle)
                history = chat_agent.read_history()
                answer, citations = chat_agent.answer(question, report, ROOT, history, selected_job_key=job_key)
                chat_agent.save_exchange(question.strip(), answer, citations)
                self.respond_json(200, {"answer": answer, "citations": citations})
            except (OSError, ValueError, RuntimeError, KeyError) as exc:
                print(f"Local chat failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                self.respond_json(503, {"error": f"Local assistant unavailable ({type(exc).__name__})."})

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--sign-in-link", action="store_true", help="Issue a short-lived, one-use local browser link")
    group.add_argument("--phone-link", action="store_true",
                       help="Issue a short-lived, one-use sign-in link for your phone's private HTTPS address")
    group.add_argument("--revoke-sessions", action="store_true",
                       help="End every signed-in browser, phone included, and cancel unused sign-in links")
    group.add_argument("--open-browser", action="store_true", help="Open Northstar in the Windows default browser")
    group.add_argument("--serve", action="store_true")
    parser.add_argument("--private-host", help="With --phone-link: which configured private host to use")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        sessions = dashboard_auth.BrowserSessions(SESSION_DB)
        if args.sign_in_link:
            print(sign_in_link(sessions))
        elif args.phone_link:
            hosts = private_access.load(ROOT).hosts
            host = (args.private_host or "").strip().lower() or (hosts[0] if hosts else "")
            if host not in hosts:
                print("No private host is configured. Approve and complete the setup in docs/mobile-access.md first.",
                      file=sys.stderr)
                return 1
            print(sign_in_link(sessions, host))
            print(f"Open or paste this on your phone within {dashboard_auth.LINK_SECONDS // 60} minutes. "
                  "It works once; do not share it.", file=sys.stderr)
        elif args.revoke_sessions:
            print(f"Ended {sessions.revoke_all()} sign-in record(s). Every browser must sign in again.")
        elif args.open_browser:
            open_windows_browser(sessions)
        else:
            policy = private_access.load(ROOT)
            server = ThreadingHTTPServer((HOST, PORT), handler_for(sessions, access=policy))
            print(f"Dashboard listening on {HOST}:{PORT} only.", flush=True)
            if policy.enabled:
                print("Accepting private HTTPS proxy requests for: " + ", ".join(policy.hosts), flush=True)
            server.serve_forever()
    except subprocess.SubprocessError:
        print("Could not start the Northstar service or open the Windows browser.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, sqlite3.Error, private_access.ConfigError) as exc:
        print(f"Dashboard failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
