"""Server-rendered Northstar panels plus the small client script that powers the interactive ones.

Every value that reaches HTML is escaped here. The client script builds DOM nodes with textContent only.
"""

from datetime import datetime, timedelta, timezone
import html
from zoneinfo import ZoneInfo

import source_coverage

REC_CLASS = {"APPLY": "succeeded", "MAYBE": "deferred", "NEEDS VERIFICATION": "deferred",
             "SKIP": "failed", "ALREADY APPLIED": "failed"}
STATUS_CLASS = {"Applied": "succeeded", "Recruiter contacted": "succeeded", "Interview scheduled": "succeeded",
                "Interview completed": "succeeded", "Offer received": "succeeded", "Rejected": "failed",
                "Withdrawn": "failed", "Archived": "failed"}
FRESHNESS_CLASS = {"fresh": "succeeded", "partial": "deferred", "stale": "failed", "never": "failed",
                   "unknown": "deferred"}
RUN_CLASS = {"success": "succeeded", "succeeded": "succeeded", "partial": "deferred", "failure": "failed",
             "failed": "failed", "interrupted": "failed"}


def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def local_time(value):
    try:
        return datetime.fromisoformat(value).astimezone(ZoneInfo("America/Chicago")).strftime("%b %d, %I:%M %p %Z")
    except (ValueError, TypeError):
        return "Never" if not value else "Unavailable"


def _moment(value):
    try:
        moment = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def number(value, digits=1, unit=""):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    text = f"{value:,.{digits}f}".rstrip("0").rstrip(".") if digits else f"{value:,.0f}"
    return text + unit


def percent(value):
    return "—" if isinstance(value, bool) or not isinstance(value, (int, float)) else f"{value * 100:.0f}%"


def _item_text(item):
    return item.get("text", "") if isinstance(item, dict) else item


def _list(items, empty=""):
    rows = "".join(f"<li>{esc(_item_text(item))}</li>" for item in items or [] if _item_text(item))
    return f"<ul>{rows}</ul>" if rows else (f'<p class="muted">{esc(empty)}</p>' if empty else "")


def _evidence_list(items, empty):
    rows = []
    for item in items or []:
        if not isinstance(item, dict):
            rows.append(f"<li>{esc(item)}</li>")
            continue
        excerpt = item.get("excerpt")
        source = item.get("source")
        rows.append(f"<li>{esc(item.get('text'))}"
                    + (f'<br><small>“{esc(excerpt)}”</small>' if excerpt else "")
                    + (f'<br><small>Source: {esc(source)}</small>' if source else "") + "</li>")
    return f"<ul>{''.join(rows)}</ul>" if rows else f'<p class="muted">{esc(empty)}</p>'


# --- Fit -------------------------------------------------------------------------------------------------
def fit_badge(job):
    fit = job.get("fit")
    if not isinstance(fit, dict) or not fit.get("recommendation"):
        return ""
    recommendation = fit["recommendation"]
    total = fit.get("total")
    note = (f" (would be {fit['provisional']})" if fit.get("provisional") and fit["provisional"] != recommendation
            else "")
    label = f"{number(total, 0)}/100 · {recommendation}{note}" + (" · priority" if fit.get("priority") else "")
    return (f'<span class="fit-chip {REC_CLASS.get(recommendation, "deferred")}" '
            f'title="Explainable fit score; open the posting for the full breakdown">{esc(label)}</span>')


def fit_breakdown(job):
    """The per-category table and evidence lists. Large, so the page loads it only when the user opens it."""
    fit = job.get("fit")
    rows, details = [], []
    for name, category in ((fit or {}).get("categories") or {}).items():
        neutral = " · neutral until verified" if category.get("neutral") or category.get("needs_verification") else ""
        rows.append(f'<tr><th scope="row">{esc(category.get("label", name))}</th>'
                    f'<td>{esc(number(category.get("weight")))}%</td><td>{esc(number(category.get("score"), 0))}</td>'
                    f'<td>{esc(number(category.get("weighted")))}</td><td>{esc(category.get("detail"))}{esc(neutral)}</td></tr>')
        details.append(
            f'<details class="fit-cat"><summary>{esc(category.get("label", name))} — {esc(number(category.get("score"), 0))}'
            f'/100</summary><p><strong>Verified from your résumé evidence</strong></p>'
            f'{_evidence_list(category.get("verified"), "Nothing verified for this category.")}'
            f'<p><strong>Assumptions (not verified)</strong></p>'
            f'{_evidence_list(category.get("assumptions"), "None.")}'
            f'<p><strong>Gaps / missing evidence</strong></p>{_evidence_list(category.get("gaps"), "None found.")}'
            f'<p><strong>Posting evidence</strong></p>{_evidence_list(category.get("evidence"), "None extracted.")}</details>')
    return ('<div class="table-wrap"><table class="data"><thead><tr><th>Category</th><th>Weight</th><th>Score</th>'
            '<th>Weighted</th><th>Basis</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>'
            + "".join(details) + '<p class="muted">Weights and thresholds come from your candidate profile and can be '
            'changed there. A neutral category was not penalised for missing information.</p>')


def render_fit(job):
    fit = job.get("fit")
    if not isinstance(fit, dict):
        return '<p class="muted">No fit score has been computed for this posting yet.</p>'
    recommendation = fit.get("recommendation") or "NEEDS VERIFICATION"
    if not fit.get("available", True):
        return (f'<div class="fit-panel"><div class="fit-head"><span class="pill {REC_CLASS.get(recommendation, "deferred")}">'
                f'{esc(recommendation)}</span></div>{_list(fit.get("why"))}</div>')
    thresholds = fit.get("thresholds") or {}
    provisional = fit.get("provisional")
    head = (f'<div class="fit-head"><span class="fit-total">{esc(number(fit.get("total"), 0))}<small>/100</small></span>'
            f'<span class="pill {REC_CLASS.get(recommendation, "deferred")}">{esc(recommendation)}</span>'
            + (f'<span class="muted">would be {esc(provisional)} once the open checks are resolved</span>'
               if provisional and provisional != recommendation else "")
            + ('<span class="pill succeeded">PRIORITY</span>' if fit.get("priority") else "")
            + f'<span class="muted">APPLY/MAYBE needs {esc(thresholds.get("min_fit", 70))}+ · '
              f'priority {esc(thresholds.get("priority_fit", 85))}+</span></div>')
    blockers = "".join(f"<li>{esc(item.get('text') if isinstance(item, dict) else item)}</li>"
                       for item in fit.get("blockers") or [])
    exclusions = "".join(
        f"<li><strong>{'Hard exclusion' if item.get('hard') else 'Preference'}:</strong> {esc(item.get('text'))}</li>"
        for item in fit.get("exclusions") or [])
    cautions = "".join(f"<li>{esc(item.get('text') if isinstance(item, dict) else item)}</li>"
                       for item in fit.get("cautions") or [])
    duplicates = "".join(
        f"<li>{esc(item.get('title') or item.get('job_key'))} · {esc(item.get('source') or '')}</li>"
        for item in fit.get("duplicate_details") or [] if isinstance(item, dict))
    key = job.get("job_key")
    body = ('<p class="muted">Loading…</p>' if key else fit_breakdown(job))
    return (
        f'<div class="fit-panel">{head}{_list(fit.get("why"))}'
        + (f'<p class="muted">Suggested master résumé: <strong>{esc(fit.get("resume_track"))}</strong>'
           f'{" · role style: " + esc(fit.get("role_style")) if fit.get("role_style") else ""}</p>'
           if fit.get("resume_track") else "")
        + (f'<p class="exclusion"><strong>Exclusions</strong></p><ul>{exclusions}</ul>' if exclusions else "")
        + (f'<p><strong>Open checks that keep this from APPLY</strong></p><ul>{blockers}</ul>' if blockers else "")
        + (f'<p><strong>Cautions</strong></p><ul>{cautions}</ul>' if cautions else "")
        + (f'<p><strong>Possible duplicates on other sources</strong></p><ul>{duplicates}</ul>' if duplicates else "")
        + '<details class="fit-more"' + (f' data-job="{esc(key)}"' if key else "")
        + '><summary>Why this score — category breakdown and evidence</summary>'
          f'<div class="fit-more-body" aria-live="polite">{body}</div></details></div>')


# --- Lifecycle shell -------------------------------------------------------------------------------------
def lifecycle_shell(key):
    return (f'<details class="lifecycle" data-job="{esc(key)}"><summary>Application tracking — status, history, '
            f'recruiter, interviews and feedback</summary><div class="lc-body" aria-live="polite">'
            f'<p class="muted">Loading…</p></div></details>')


def render_pipeline(rows, funnel):
    current = (funnel or {}).get("current") or {}
    chips = "".join(f'<span class="stage-chip"><strong>{esc(count)}</strong>{esc(name)}</span>'
                    for name, count in current.items() if count)
    shown = [row for row in rows if row.get("status") not in ("Discovered", "Evaluated")]
    body = "".join(
        f'<tr><td><strong>{esc(row.get("job_title") or row.get("job_key"))}</strong><br>'
        f'<small>{esc(row.get("employer"))} · {esc(row.get("location"))}</small></td>'
        f'<td><span class="pill {STATUS_CLASS.get(row.get("status"), "deferred")}">{esc(row.get("status"))}</span></td>'
        f'<td>{esc(local_time(row.get("since")))}</td>'
        f'<td>{esc(number(row.get("fit_total"), 0))} {esc(row.get("fit_recommendation") or "")}</td></tr>'
        for row in shown[:200])
    table = (f'<div class="table-wrap"><table class="data"><thead><tr><th>Posting</th><th>Status</th><th>Since</th>'
             f'<th>Fit when tracked</th></tr></thead><tbody>{body}</tbody></table></div>' if body else
             '<p class="muted">Nothing has been shortlisted yet. Postings move to Shortlisted when they are '
             'recommended APPLY or saved to your watchlist, and to Résumé generated when you create a tailored résumé.</p>')
    return (f'<section id="pipeline" class="section"><h2>Application pipeline</h2>'
            f'<p class="lead">Every posting is tracked from Discovered to its outcome with an auditable history. '
            f'Northstar never submits an application; only you can record Applied, and a requisition that is '
            f'already applied can never be recorded twice.</p>'
            f'<div class="stage-chips">{chips or "<span class=muted>No tracked postings yet.</span>"}</div>{table}</section>')


# --- Operations ------------------------------------------------------------------------------------------
def _duration(seconds):
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return "—"
    return f"{seconds:.0f}s" if seconds < 90 else f"{seconds / 60:.1f}m"


def _age(seconds):
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return ""
    return f"{seconds / 3600:.1f}h ago" if seconds < 172800 else f"{seconds / 86400:.1f}d ago"


def render_sources(ops):
    rows = []
    for source in ops.get("sources", []):
        fresh = source.get("freshness") or {}
        state = fresh.get("state", "unknown")
        retry = source.get("retry_status") or ""
        failures = source.get("consecutive_failures") or 0
        rows.append(
            f'<tr><th scope="row">{esc(source.get("source"))}</th>'
            f'<td><span class="pill {RUN_CLASS.get(source.get("last_status"), "deferred")}">'
            f'{esc((source.get("last_status") or "none").upper())}</span></td>'
            f'<td><span class="pill {FRESHNESS_CLASS.get(state, "deferred")}">{esc(state.upper())}</span> '
            f'<small>{esc(_age(fresh.get("age_seconds")))}</small></td>'
            f'<td>{esc(local_time(source.get("last_success_at")))}</td>'
            f'<td>{esc(local_time(source.get("window_start")))} → {esc(local_time(source.get("window_end")))}</td>'
            f'<td>{esc(source.get("retrieved", "—"))} / {esc(source.get("processed", "—"))}</td>'
            f'<td>{esc(source.get("failed_requests", 0))}</td><td>{esc(_duration(source.get("duration_seconds")))}</td>'
            f'<td>{esc(source.get("error") or "")}'
            + (f'<br><small>{esc(failures)} consecutive failure(s) · {esc(retry)}</small>' if failures or retry else "")
            + "</td></tr>")
    if not rows:
        return ('<p class="muted">No source has recorded a run yet. Each source tracks its own last successful '
                'window, so one source failing never advances another source’s watermark.</p>')
    return ('<div class="table-wrap"><table class="data"><thead><tr><th>Source</th><th>Last run</th><th>Freshness</th>'
            '<th>Last success</th><th>Last window</th><th>Retrieved / processed</th><th>Failed requests</th>'
            '<th>Duration</th><th>Detail</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>')


def render_inference(health):
    if not isinstance(health, dict):
        return '<div class="card"><strong>Local inference:</strong> status unavailable.</div>'
    server = health.get("server", "down")
    pill = {"ready": "succeeded", "loading": "deferred"}.get(server, "failed")
    model = health.get("model") or {}
    recent = health.get("recent") or {}
    resources = health.get("resources") or {}
    tasks = "".join(f"<li>{esc(name)}: {esc(info.get('calls'))} call(s), {esc(info.get('failed'))} failed, "
                    f"mean {esc(_duration((info.get('mean_ms') or 0) / 1000) if info.get('mean_ms') else '—')}</li>"
                    for name, info in (recent.get("by_task") or {}).items())
    size = model.get("size")
    return (
        f'<div class="card"><h3>Local model service <span class="pill {pill}">{esc(server.upper())}</span></h3>'
        f'<p class="muted">{esc(health.get("fallback"))}</p>'
        f'<div class="kv"><span>Model</span><strong>{esc(model.get("file") or "—")}'
        f'{f" · {size / 1e9:.1f} GB" if isinstance(size, (int, float)) else ""}</strong>'
        f'<span>Model fingerprint</span><strong>{esc((model.get("sha256") or "—")[:16])}</strong>'
        f'<span>Runtime</span><strong>{esc(model.get("runtime") or "—")}</strong>'
        f'<span>Model load time</span><strong>{esc(number(health.get("load_seconds"), 1, " s"))}</strong>'
        f'<span>Resident memory</span><strong>{esc(number(resources.get("server_rss_mib"), 0, " MiB"))}</strong>'
        f'<span>Load average · CPUs</span><strong>{esc(number(resources.get("load_average"), 2))} · {esc(resources.get("cpus", "—"))}</strong>'
        f'<span>Queue depth</span><strong>{esc(health.get("queue") if health.get("queue") is not None else "—")}</strong>'
        f'<span>Last {esc(recent.get("window_hours", 24))} h</span><strong>{esc(recent.get("calls", 0))} calls · '
        f'{esc(recent.get("failed", 0))} failed · {esc(recent.get("cached", 0))} cached</strong>'
        f'<span>Latency p50 / p95</span><strong>{esc(_duration((recent.get("p50_ms") or 0) / 1000) if recent.get("p50_ms") else "—")} / '
        f'{esc(_duration((recent.get("p95_ms") or 0) / 1000) if recent.get("p95_ms") else "—")}</strong>'
        f'<span>Throughput · first token</span><strong>{esc(number(recent.get("mean_tokens_per_second"), 1, " tok/s"))} · '
        f'{esc(number(recent.get("mean_ttft_ms"), 0, " ms"))}</strong></div>'
        + (f'<ul>{tasks}</ul>' if tasks else "")
        + (f'<p class="error">Last error: {esc(recent.get("last_error"))}</p>' if recent.get("last_error") else "")
        + '</div>')


def render_run_alert(ops):
    """A short warning for the top of the page when the last search failed or a scheduled one never ran."""
    if not isinstance(ops, dict) or ops.get("unavailable"):
        return ""
    problems = []
    last = ops.get("last_cycle") or {}
    if last.get("status") in ("failed", "interrupted"):
        problems.append(f"The last search run {esc(last['status'])} ({esc(local_time(last.get('started_at')))})")
    missed = [item for item in ops.get("missed_runs") or [] if not item.get("recovered_by")]
    if missed:
        problems.append(f"{len(missed)} scheduled run(s) did not happen")
    if not problems:
        return ""
    return (f'<div class="notice attention" role="alert"><strong>{"; ".join(problems)}.</strong> '
            '<a href="#agents">Details</a></div>')


GAP_LABELS = ("Skipped: time budget", "Board time cap", "Rate limited (HTTP 429)", "Request ceiling", "Timed out",
              "Failed", "Partially read", "Not connected")


def coverage_gaps(coverage):
    """Why sources in one search were not read completely, grouped so starvation and throttling stand out."""
    groups = {label: [] for label in GAP_LABELS}
    for name, item in (coverage or {}).items():
        if not isinstance(item, dict) or item.get("kind") == "family" or item.get("status") == "searched":
            continue
        status = str(item.get("status") or "")
        text = " ".join([str(item.get("error") or ""), *map(str, item.get("issues") or [])]).lower()
        label = ("Not connected" if status in ("not connected", "deferred") else
                 "Skipped: time budget" if "time budget" in text else
                 "Board time cap" if "time cap" in text else
                 "Rate limited (HTTP 429)" if "429" in text or "rate limit" in text else
                 "Request ceiling" if "ceiling" in text else
                 "Timed out" if "timed out" in text or "timeout" in text else
                 "Failed" if status == "failed" else "Partially read")
        groups[label].append(str(name))
    return {label: sorted(names, key=str.casefold) for label, names in groups.items() if names}


def _share(part, whole):
    return f"{part} ({100 * part / whole:.0f}%)" if whole else "—"


def render_families(families):
    """Coverage and recovery by source family: what was actually read, what was never tried, what each produced."""
    rows = []
    for item in families or []:
        boards = item.get("boards", 0)
        recovery = (f'{item["recovered"]} of {item["episodes"]}'
                    + (f' · median {item["median_runs_to_recover"]:g} run(s) lost'
                       if item.get("median_runs_to_recover") is not None else "")
                    + (f' · {item["open"]} still open' if item.get("open") else "")) if item.get("episodes") else "—"
        produced = (f'{esc(item["latest_qualified"])} / {esc(item["latest_recommended"])} / '
                    f'{esc(item["latest_only_here"])}' if item.get("has_outcomes") else "—")
        problems = item.get("starved_sources") or []
        rows.append(
            f'<tr><th scope="row">{esc(item.get("family"))}</th><td>{esc(boards)}</td>'
            f'<td>{esc(_share(item.get("read_24h", 0), boards))}</td>'
            f'<td>{esc(_share(item.get("read_72h", 0), boards))}</td>'
            f'<td>{esc(item.get("complete", 0))} / {esc(item.get("partial", 0))}</td>'
            f'<td>{esc(item.get("skipped", 0))}</td><td>{esc(item.get("failed", 0))}</td>'
            f'<td>{esc(item.get("starved", 0))}'
            + (f'<br><small>{esc(", ".join(problems[:4]))}{" …" if len(problems) > 4 else ""}</small>' if problems else "")
            + f'</td><td>{esc(item.get("chronic", 0))}</td><td>{esc(recovery)}</td><td>{produced}</td></tr>')
    if not rows:
        return ""
    return ('<h3>Source coverage by family</h3>'
            '<p class="muted">A board is “read” when a run retrieved any of it. “Skipped” boards were never tried because '
            'the cycle ran out of time; “failed” boards were tried and could not be read; “starved” boards have not been '
            'read in 48 hours. Recovery counts runs of consecutive failures that a later run ended, over 14 days. '
            'Qualified / recommended / only here come from the latest search after de-duplication.</p>'
            '<div class="table-wrap"><table class="data"><thead><tr><th>Family</th><th>Boards</th><th>Read in 24 h</th>'
            '<th>Read in 72 h</th><th>Complete / partial</th><th>Skipped</th><th>Failed</th><th>Starved</th>'
            '<th>Failing 3+ runs</th><th>Recovered</th><th>Qualified / recommended / only here</th></tr></thead><tbody>'
            + "".join(rows) + '</tbody></table></div>')


def render_run_history(ops, runs, coverage):
    """Duration, coverage and gaps per run, from the cycle records and the saved discovery metrics."""
    rows = []
    for cycle in (ops.get("recent_cycles") or [])[:12]:
        start, end = _moment(cycle.get("started_at")), _moment(cycle.get("finished_at"))
        match = next((run for run in runs or [] if start and (moment := _moment(run.get("started_at")))
                      and start <= moment <= (end or start + timedelta(hours=3))), None)
        totals, sources = (match or {}).get("totals") or {}, (match or {}).get("sources") or {}
        status = cycle.get("status") or ""
        read = (f'{sources.get("searched", 0)} / {sources.get("partial", 0)} / {sources.get("failed", 0)}'
                if match else "—")
        rows.append(
            f'<tr><th scope="row">{esc(local_time(cycle.get("started_at")))}</th>'
            f'<td><span class="pill {RUN_CLASS.get(status, "deferred")}">{esc(status.upper())}</span></td>'
            f'<td>{esc(_duration((end - start).total_seconds()) if start and end else "—")}</td>'
            f'<td>{esc(totals.get("jobs", "—"))}</td><td>{esc(totals.get("recommended", "—"))}</td>'
            f'<td>{esc(read)}</td><td>{esc(cycle.get("error") or "")}</td></tr>')
    table = ('<div class="table-wrap"><table class="data"><thead><tr><th>Started</th><th>Result</th><th>Duration</th>'
             '<th>Postings screened</th><th>Recommended</th><th>Sources read / partial / failed</th><th>Error</th>'
             '</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>') if rows else \
        '<p class="muted">No run has been recorded yet.</p>'
    gaps = "".join(
        f'<li><strong>{esc(label)} ({len(names)}):</strong> {esc(", ".join(names[:12]))}'
        + (f' and {len(names) - 12} more' if len(names) > 12 else "") + '</li>'
        for label, names in coverage_gaps(coverage).items())
    return ('<h3>Run history</h3>' + table + '<h3>Gaps in the latest search</h3>'
            + (f'<ul>{gaps}</ul>' if gaps else '<p class="muted">Every configured source was read completely.</p>'))


def render_operations(ops, health, runs=None, coverage=None, outcomes=None):
    if not isinstance(ops, dict) or ops.get("unavailable") or "sources" not in ops:
        banner = ('<div class="notice"><strong>Operations data is not available yet.</strong> It appears after the '
                  'first scheduled or manual search cycle.</div>')
        return banner + render_inference(health)
    attention = ops.get("needs_attention")
    reasons = "; ".join(ops.get("attention_reasons") or [])
    banner = (f'<div class="notice attention"><strong>Needs attention:</strong> {esc(reasons)}</div>' if attention else
              '<div class="notice ok"><strong>Healthy.</strong> Every source refreshed recently and no scheduled run was '
              'missed.</div>')
    missed = "".join(
        f'<li>{esc(local_time(item.get("slot")))} · '
        + (f'recovered by the {esc(local_time(item["recovered_by"].get("started_at")))} run '
           f'({esc(item["recovered_by"].get("status"))})' if item.get("recovered_by") else
           'not recovered yet — the next successful run searches back to each source’s last good window')
        + '</li>' for item in ops.get("missed_runs", []))
    hours = ", ".join(f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}" for h in ops.get("schedule_hours", []))
    return (
        banner
        + f'<p class="lead">Next scheduled run: <strong>{esc(local_time((ops.get("next_run") or {}).get("at")))}</strong>'
          f' · schedule {esc(hours)} Central · each source recovers from its own last successful window.</p>'
        + f'<h3>Missed scheduled runs (last 7 days)</h3>'
        + (f'<ul>{missed}</ul>' if missed else '<p class="muted">None.</p>')
        + render_families(source_coverage.with_outcomes(ops.get("families"), outcomes))
        + '<h3>Sources and watermarks</h3>' + render_sources(ops)
        + render_run_history(ops, runs, coverage)
        + render_inference(health))


# --- Analytics -------------------------------------------------------------------------------------------
def _table(headers, rows):
    if not rows:
        return '<p class="muted">Not enough data yet.</p>'
    head = "".join(f"<th>{esc(item)}</th>" for item in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap"><table class="data"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _status_note(status):
    return ' <small class="muted">(small sample)</small>' if status == "insufficient_data" else ""


def render_calibration(proposal):
    if not proposal:
        return ""
    changes = proposal.get("changes") or []
    notes = "".join(f"<li>{esc(item)}</li>" for item in proposal.get("notes") or [])
    rows = [[esc(item["category"]), esc(number(item["from"])), esc(number(item["to"])), esc(item["reason"])]
            for item in changes]
    rows += [[esc(item["path"]), esc(item["from"]), esc(item["to"]), esc(item["reason"])]
             for item in proposal.get("profile_changes") or []]
    apply = (f'<button type="button" class="button apply-calibration" data-fingerprint="{esc(proposal.get("fingerprint"))}">'
             f'Apply this proposal to my profile</button><span id="calibration-result" role="status"></span>'
             if rows and proposal.get("fingerprint") else "")
    return (f'<div class="panel"><h3>Scoring calibration from your feedback</h3>'
            f'<p class="muted">{esc(proposal.get("rows_used", 0))} feedback row(s) used. Proposals are bounded, '
            f'never touch your career facts, and are only saved when you apply them.</p>'
            f'{_table(["Setting", "Current", "Proposed", "Why"], rows)}<ul>{notes}</ul>{apply}</div>')


def render_analytics(data, proposal=None):
    if not isinstance(data, dict):
        return ('<section id="analytics" class="section"><h2>Career analytics</h2>'
                '<div class="notice">Analytics are unavailable right now.</div></section>')
    discovery = data.get("discovery") or {}
    counts = discovery.get("recommendation_counts") or {}
    funnel = (data.get("funnel") or {}).get("ever_reached") or {}
    quality = data.get("recommendation_quality") or {}
    overall = quality.get("overall") or {}
    pay = data.get("compensation") or {}
    response = data.get("recruiter_response") or {}
    metrics = "".join(
        f'<div class="metric"><span class="metric-label">{esc(label)}</span><strong>{esc(value)}</strong>'
        f'<small>{esc(note)}</small></div>' for label, value, note in (
            ("Discovered", discovery.get("discovered", "—"), "relevant jobs in the latest report"),
            ("Recommended", discovery.get("recommended", "—"), "APPLY in the latest report"),
            ("Excluded", discovery.get("excluded", "—"), "by hard rules"),
            ("Applied", funnel.get("Applied", 0), "confirmed by you or your ledger")))
    reasons_heading = '<h3>Why jobs were excluded</h3>'
    reasons = (_table(["Reason", "Jobs"],
                      [[esc(item["reason"]), esc(item["count"])] for item in discovery.get("exclusion_reasons", [])]))
    companies = _table(["Company", "Jobs", "Best fit", "Average fit"],
                       [[esc(i["company"]), esc(i["jobs"]), esc(number(i["max_fit"], 0)), esc(number(i["avg_fit"], 1))]
                        for i in data.get("highest_fit_companies", [])[:10]])
    families = _table(["Role family", "Tracked", "Applied", "Interviews", "Interview rate"],
                      [[esc(i["family"]), esc(i["tracked"]), esc(i["applied"]), esc(i["interviews"]),
                        esc(percent(i["interview_rate"])) + _status_note(i.get("status"))]
                       for i in data.get("role_families", [])])
    versions = _table(["Résumé version", "Applied", "Interviews", "Offers", "Interview rate"],
                      [[esc(i["resume_version"]), esc(i["applied"]), esc(i["interviews"]), esc(i["offers"]),
                        esc(percent(i["interview_rate"])) + _status_note(i.get("status"))]
                       for i in data.get("resume_versions", [])])
    sources = _table(["Source", "Scored", "High fit", "High-fit share"],
                     [[esc(i["source"]), esc(i["scored"]), esc(i["high_fit"]),
                       esc(percent(i["high_fit_share"])) + _status_note(i.get("status"))]
                      for i in data.get("source_quality", [])[:15]])
    skills = (data.get("top_skills") or {}).get("skills", [])[:15]
    skill_rows = _table(["Skill in high-fit postings", "Postings", "Share"],
                        [[esc(i["skill"]), esc(i["jobs"]), esc(percent(i["share"]))] for i in skills])
    return (
        '<section id="analytics" class="section"><h2>Career analytics</h2>'
        '<p class="lead">Counts come from the latest search and your recorded outcomes. Application volume is not '
        'treated as quality; rates are marked when the sample is too small to trust.</p>'
        f'<div class="metrics">{metrics}</div>'
        f'<div class="grid"><div class="panel"><h3>Recommendation quality</h3>'
        f'<p>{esc(quality.get("message", ""))}</p><p class="muted">{esc(quality.get("note", ""))}</p>'
        f'<p><strong>Verdicts:</strong> {esc(overall.get("verdicts", 0))} · '
        f'<strong>Precision:</strong> {esc(percent(overall.get("precision")))}</p></div>'
        f'<div class="panel"><h3>Compensation (validated annual base)</h3>'
        f'<p>{esc(pay.get("roles", 0))} role(s) · average midpoint '
        f'<strong>{esc(number(pay.get("avg_base_midpoint"), 0))}</strong></p>'
        f'<p class="muted">{esc(pay.get("basis", ""))}</p></div>'
        f'<div class="panel"><h3>Recruiter response time</h3><p>{esc(response.get("responses", 0))} response(s) · '
        f'mean {esc(number(response.get("mean_days"), 1, " days"))} · median {esc(number(response.get("median_days"), 1, " days"))}'
        f'{_status_note(response.get("status"))}</p><p class="muted">{esc(response.get("awaiting_response", 0))} awaiting a response.</p></div></div>'
        f'{reasons_heading}{reasons}<h3>Highest-fit companies</h3>{companies}<h3>Role families and interviews</h3>{families}'
        f'<h3>Résumé versions and results</h3>{versions}<h3>Sources and opportunity quality</h3>{sources}'
        f'<h3>Skills in high-fit postings</h3>{skill_rows}{render_calibration(proposal)}</section>')


# --- Discovery -------------------------------------------------------------------------------------------
ACCESS_CLASS = {"direct": "succeeded", "indirect": "deferred", "partial": "deferred", "unavailable": "failed",
                "failed": "failed"}
DISCOVERY_ROWS = 25
FUNNEL = (("retrieved", "Retrieved"), ("rejected", "Rejected"), ("duplicate", "Duplicates"),
          ("evaluated", "Evaluated"), ("previously_applied", "Previously applied"), ("qualified", "Qualified"),
          ("recommended", "Recommended"))


def _count(value):
    return "—" if isinstance(value, bool) or not isinstance(value, (int, float)) else f"{value:,.0f}"


def _delta(now, before):
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in (now, before)):
        return ""
    change = now - before
    return f"{'+' if change > 0 else '−' if change < 0 else '±'}{abs(change):,.0f} vs previous run"


def _discovery_funnel(metrics, previous):
    totals = metrics.get("totals") or {}
    before = (previous or {}).get("totals") or {}
    chips = "".join(
        f'<span class="stage-chip"><span>{esc(label)}</span><strong>{esc(_count(totals.get(key)))}</strong>'
        + (f'<small class="muted">{esc(_delta(totals.get(key), before.get(key)))}</small>' if before else "")
        + '</span>' for key, label in FUNNEL)
    carried = totals.get("carried_forward")
    return (f'<div class="stage-chips" aria-label="Discovery funnel">{chips}</div>'
            f'<p class="muted">Recommended means a qualified posting with a fit score of {esc(metrics.get("min_fit"))} '
            'or higher.'
            + (f' {esc(_count(carried))} posting(s) were carried forward from an earlier run and are not counted '
               'as retrieved now.' if carried else '') + '</p>')


def _reason_note(reasons):
    items = sorted((reasons or {}).items(), key=lambda item: (-item[1], item[0]))
    return ('<br><small class="muted">' + esc(" · ".join(f"{name} {count}" for name, count in items)) + '</small>'
            if items else "")


def _discovery_sources(sources):
    rows = []
    ranked = sorted(sources.items(), key=lambda item: (-(item[1].get("retrieved") or 0), item[0].casefold()))
    for name, row in ranked:
        access = row.get("access")
        label = row.get("access_label") or "Not reported"
        pill = f'<span class="pill {ACCESS_CLASS.get(access, "deferred")}">{esc(label.upper())}</span>'
        capped = row.get("capped") or 0
        rows.append([
            f'<strong>{esc(name)}</strong>',
            pill + (f'<br><small class="muted">{esc(_count(capped))} not read in full</small>' if capped else ""),
            esc(_count(row.get("retrieved"))),
            esc(_count(row.get("rejected"))) + _reason_note(row.get("rejected_reasons")),
            esc(_count(row.get("duplicate"))), esc(_count(row.get("evaluated"))),
            esc(_count(row.get("previously_applied"))), esc(_count(row.get("qualified"))),
            esc(_count(row.get("only_here"))), esc(_count(row.get("recommended")))])
    return _table(["Source", "Access", "Retrieved", "Rejected", "Duplicates", "Evaluated", "Previously applied",
                   "Qualified", "Qualified only here", "Recommended"], rows)


def _discovery_dimension(title, rows, label):
    ranked = sorted(rows.items(), key=lambda item: (-(item[1].get("retrieved") or 0),
                                                    -(item[1].get("recommended") or 0), item[0].casefold()))
    shown = [[f'<strong>{esc(name)}</strong>', esc(_count(row.get("retrieved"))), esc(_count(row.get("rejected"))),
              esc(_count(row.get("duplicate"))), esc(_count(row.get("evaluated"))),
              esc(_count(row.get("previously_applied"))), esc(_count(row.get("qualified"))),
              esc(_count(row.get("recommended")))] for name, row in ranked[:DISCOVERY_ROWS]]
    more = len(ranked) - DISCOVERY_ROWS
    return (f'<h3>{esc(title)}</h3>'
            + _table([label, "Retrieved", "Rejected", "Duplicates", "Evaluated", "Previously applied", "Qualified",
                      "Recommended"], shown)
            + (f'<p class="muted">{esc(more)} more row(s) are in the stored metrics.</p>' if more > 0 else ""))


def _discovery_imbalance(imbalance):
    rows = [[f'<strong>{esc(item.get("employer"))}</strong>', esc(_count(item.get("retrieved"))),
             esc(f'{item.get("retrieved_share", 0)}%'), esc(_count(item.get("recommended"))),
             esc(f'{item.get("recommended_share", 0)}%'), esc(item.get("gap", 0)),
             (f'<span class="pill deferred">{esc(item["flag"].upper())}</span>' if item.get("flag") else "")]
            for item in imbalance.get("rows", [])]
    return ('<h3>Employer balance</h3>'
            f'<p class="muted">{esc(imbalance.get("notice"))}</p>'
            + _table(["Employer", "Retrieved", "Share of retrieved", "Recommended", "Share of recommended",
                      "Gap (points)", "Flag"], rows))


def _discovery_runs(runs):
    rows = []
    for run in runs or []:
        totals = run.get("totals") or {}
        rows.append([esc(local_time(run.get("started_at"))),
                     *(esc(_count(totals.get(key))) for key in
                       ("retrieved", "rejected", "duplicate", "evaluated", "qualified", "recommended"))])
    return ('<h3>Recent runs</h3>'
            + _table(["Run", "Retrieved", "Rejected", "Duplicates", "Evaluated", "Qualified", "Recommended"], rows))


def render_discovery(metrics, previous=None, runs=None):
    """The Discovery panel: the funnel, then per source, employer and job family, then the employer balance."""
    head = ('<div class="panel" id="discovery-panel"><h3>Discovery</h3>'
            '<p class="lead">How many postings each source returned, why postings were set aside before '
            'qualification, and what survived. Discovery is not a recommendation: only postings that pass the '
            'evidence screen and reach the fit threshold are recommended.</p>')
    if not isinstance(metrics, dict) or not isinstance(metrics.get("totals"), dict):
        return (head + '<p class="muted">Discovery metrics are not available in this saved run. They appear after '
                'the next search cycle.</p>' + (_discovery_runs(runs) if runs else "") + '</div>')
    return (head + _discovery_funnel(metrics, previous)
            + '<h3>By source</h3>' + _discovery_sources(metrics.get("sources") or {})
            + _discovery_dimension("By employer", metrics.get("employers") or {}, "Employer")
            + _discovery_dimension("By job family", metrics.get("families") or {}, "Job family")
            + _discovery_imbalance(metrics.get("imbalance") or {})
            + (_discovery_runs(runs) if runs else "")
            + '<p class="muted">A posting found by several sources is credited to each source; the totals count it '
              'once. Rejected counts only postings set aside with a recorded reason; employer and job-family '
              'rows show — where a count is not known.</p></div>')


def render_employer_discovery(summary):
    """Show bounded registry expansion separately from postings retrieved in the current cycle."""
    summary = summary if isinstance(summary, dict) else {}
    if not summary:
        return ""
    if not summary.get("available"):
        return ('<div class="panel" id="employer-discovery"><h3>Employer registry discovery</h3>'
                '<p class="muted">Additional employer discovery is unavailable in this installation.</p></div>')
    if summary.get("error"):
        return (f'<div class="panel" id="employer-discovery"><h3>Employer registry discovery</h3>'
                f'<p class="notice attention">Discovery failed ({esc(summary["error"])}); no coverage is claimed.</p></div>')
    found = summary.get("found") or []
    notice = summary.get("aborted") or ""
    return ('<div class="panel" id="employer-discovery"><h3>Employer registry discovery</h3>'
            f'<p>{esc(summary.get("probed", 0))}/{esc(summary.get("budget", 0))} bounded board probes; '
            f'{esc(len(found))} new board(s) found, saved as unverified.</p>'
            + (f'<p class="muted">{esc(notice)}</p>' if notice else "")
            + '</div>')


# --- Profile ---------------------------------------------------------------------------------------------
def profile_section():
    return ('<section id="profile" class="section"><h2>Candidate profile</h2>'
            '<p class="lead">Your preferences drive the fit score, hard filters, thresholds and résumé-track suggestions. '
            'Saving re-scores the saved postings on this mini PC; no source code changes are needed. Career facts '
            'and résumé content are never edited here.</p>'
            '<div id="profile-editor"><p class="muted">Loading your profile…</p></div></section>')


STYLE = """
.fit-chip{display:inline-block;margin-top:5px;border:1px solid var(--line);border-radius:5px;padding:2px 7px;font-size:.72rem;font-weight:700;letter-spacing:.02em;font-variant-numeric:tabular-nums}
.fit-chip small{opacity:.7}
.fit-chip.succeeded{color:var(--accent);background:var(--accent-bg);border-color:transparent}
.fit-chip.deferred{color:var(--warning);background:var(--warning-bg);border-color:transparent}
.fit-chip.failed{color:var(--negative);background:var(--negative-bg);border-color:transparent}
.fit-panel{border:1px solid var(--line);border-radius:var(--radius);background:var(--surface-2);padding:14px 16px;margin:16px 0}
.fit-head{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:8px}
.fit-total{font-size:2rem;font-weight:720;letter-spacing:-.04em;font-variant-numeric:tabular-nums}
.fit-total small{display:inline;font-size:.9rem;color:var(--muted);font-weight:500}
.fit-cat{margin:6px 0;border-top:1px solid var(--line)}
.table-wrap{overflow-x:auto;margin:10px 0}
table.data{width:100%;min-width:520px;border-collapse:collapse;font-size:.82rem}
table.data th,table.data td{border-bottom:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
table.data .pill{white-space:nowrap}
#agents h3,#analytics h3,#pipeline h3{margin:24px 0 6px}
table.data thead th{color:var(--muted);font-size:.72rem;letter-spacing:.06em;text-transform:uppercase;white-space:nowrap}
table.data tbody th{font-weight:620}
.notice.attention{background:var(--warning-bg);border-color:var(--warning);border-left-color:var(--warning)}
.notice.attention strong{color:var(--warning)}
.notice.ok{background:var(--accent-bg);border-color:var(--accent);border-left-color:var(--accent)}
.notice.ok strong{color:var(--accent)}
.kv{display:grid;grid-template-columns:minmax(150px,max-content) minmax(0,1fr);gap:6px 18px;font-size:.84rem;margin:10px 0}
.kv span{color:var(--muted)}
.stage-chips{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
.stage-chip{border:1px solid var(--line);border-radius:7px;background:var(--surface);padding:7px 11px;font-size:.8rem;display:inline-flex;gap:8px;align-items:baseline}
.stage-chip strong{font-size:1.1rem;color:var(--accent)}
.lifecycle{border-top:1px solid var(--line);margin-top:14px}
.lc-body{padding:4px 0 8px}
.lc-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}
.lc-row input,.lc-row select{width:auto;flex:1 1 150px}
.lc-block{border:1px solid var(--line);border-radius:8px;padding:12px;margin:10px 0;background:var(--surface-2)}
.lc-block h4{margin-bottom:6px}
.lc-history{font-size:.8rem;color:var(--muted)}
.profile-form fieldset{border:1px solid var(--line);border-radius:var(--radius);margin:14px 0;padding:6px 16px 14px;background:var(--surface)}
.profile-form legend{font-weight:680;padding:0 8px}
.pf-field{margin:12px 0}
.pf-help{font-size:.78rem;color:var(--muted);margin-top:3px}
.pf-map{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr));gap:8px 14px}
.pf-map label{margin:0}
.pf-checks{display:flex;flex-wrap:wrap;gap:6px 16px}
.pf-checks label{display:inline-flex;align-items:center;gap:6px;margin:0;font-weight:500}
.pf-checks input,.pf-bool input{width:auto}
.pf-rows .lc-row input[data-role=key]{flex:2 1 180px}
.pf-total{font-variant-numeric:tabular-nums}
"""


SCRIPT = r"""
(function () {
  const el = (tag, attrs, ...kids) => {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (name === 'class') node.className = value;
      else if (name === 'text') node.textContent = value;
      else node.setAttribute(name, value === true ? '' : String(value));
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return node;
  };
  async function getJSON(route) {
    const response = await fetch(route, {headers: {Accept: 'application/json'}});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Request did not complete.');
    return data;
  }
  const when = value => value ? new Date(value).toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'}) : '';
  const pillClass = status => ['Applied', 'Recruiter contacted', 'Interview scheduled', 'Interview completed', 'Offer received'].includes(status)
    ? 'succeeded' : ['Rejected', 'Withdrawn', 'Archived'].includes(status) ? 'failed' : 'deferred';
  const label = text => text.replace(/_/g, ' ');
  // Pipeline, analytics and the search rows are rendered by the server, so after a change they are refreshed
  // (same view, via the hash) the next time the user switches to one of them.
  let stale = false;
  window.addEventListener('hashchange', () => {
    if (stale && ['', 'jobs', 'overview', 'pipeline', 'analytics'].includes(location.hash.slice(1))) location.reload();
  });
  function renderLifecycle(holder, key, data, message, isError) {
    const app = data.application, labels = data.labels;
    const row = holder.closest('.job-row');
    if (row && data.history.some(event => event.to_status === 'Applied')) {
      row.dataset.applied = 'true';
      filterJobs();
    }
    const nodes = [];
    if (message) nodes.push(el('p', {class: isError ? 'error' : 'success', role: 'status', text: message}));
    nodes.push(el('p', {}, el('span', {class: 'pill ' + pillClass(app.status), text: app.status.toUpperCase()}),
      ' ', el('span', {class: 'muted', text: 'since ' + when(app.status_since)})));
    if (!data.can_apply.allowed) {
      const reason = data.can_apply.reason || '';
      nodes.push(el('div', {class: 'notice'}, /do not re-apply/i.test(reason) ? null : el('strong', {text: 'Do not re-apply. '}), reason));
    }
    const note = el('input', {type: 'text', maxlength: 500, placeholder: 'Optional note', 'aria-label': 'Note for this status change'});
    const date = el('input', {type: 'date', 'aria-label': 'Date it happened (optional)'});
    const run = async (button, payload, busy) => {
      button.disabled = true;
      const original = button.textContent; button.textContent = busy || 'Saving…';
      try {
        const next = await postJSON('/api/lifecycle', Object.assign({job_key: key}, payload));
        stale = true;
        renderLifecycle(holder, key, next, next.message, false);
      } catch (error) {
        renderLifecycle(holder, key, data, error.message, true);
      }
    };
    const moves = el('div', {class: 'lc-row'});
    for (const status of app.allowed_next) {
      if (status === 'Applied') continue;
      const guarded = ['Withdrawn', 'Offer received'].includes(status);
      const button = el('button', {type: 'button', class: 'button', text: 'Mark ' + status});
      button.addEventListener('click', () => {
        if (guarded && !window.confirm('Record "' + status + '" for this requisition? You are confirming it really happened.')) return;
        run(button, {action: 'status', status, reason: note.value, date: date.value});
      });
      moves.append(button);
    }
    if (data.can_apply.allowed) {
      const button = el('button', {type: 'button', class: 'button primary', text: 'I applied to this job'});
      button.addEventListener('click', () => {
        if (!window.confirm('Confirm that you submitted this application yourself. Northstar never submits applications, and a second application to the same requisition cannot be recorded.')) return;
        run(button, {action: 'applied', reason: note.value, date: date.value});
      });
      moves.append(button);
    }
    nodes.push(el('div', {class: 'lc-block'}, el('h4', {text: 'Move this posting forward'}),
      el('div', {class: 'lc-row'}, note, date), moves,
      el('p', {class: 'pf-help', text: 'Applied, Withdrawn and Offer received can only be recorded by you. History is append-only.'})));

    const fields = {};
    const details = el('div', {class: 'lc-block'}, el('h4', {text: 'Recruiter, notes and outcome'}));
    for (const [name, text, multiline] of [['recruiter_name', 'Recruiter name'], ['recruiter_email', 'Recruiter email'],
        ['recruiter_notes', 'Recruiter notes', true], ['notes', 'Notes for this posting', true], ['outcome', 'Outcome']]) {
      const input = multiline ? el('textarea', {maxlength: 1000, 'aria-label': text}) : el('input', {type: 'text', 'aria-label': text});
      input.value = app[name] || '';
      fields[name] = input;
      details.append(el('label', {text}), input);
    }
    const save = el('button', {type: 'button', class: 'button', text: 'Save details'});
    save.addEventListener('click', () => run(save, {action: 'update', fields: Object.fromEntries(Object.entries(fields).map(([n, i]) => [n, i.value]))}));
    details.append(save);
    nodes.push(details);

    const interviews = el('div', {class: 'lc-block'}, el('h4', {text: 'Interviews'}));
    for (const item of app.interviews) {
      const row = el('div', {class: 'lc-row'}, el('span', {text: when(item.scheduled_for) + ' · ' + label(item.kind) + (item.note ? ' · ' + item.note : '') + (item.cancelled_at ? ' · cancelled' : '')}));
      if (!item.cancelled_at) {
        const cancel = el('button', {type: 'button', class: 'button quiet', text: 'Cancel'});
        cancel.addEventListener('click', () => run(cancel, {action: 'cancel_interview', interview_id: item.id}));
        row.append(cancel);
      }
      interviews.append(row);
    }
    const when2 = el('input', {type: 'datetime-local', 'aria-label': 'Interview date and time'});
    const kind = el('select', {'aria-label': 'Interview type'}, labels.interview_kinds.map(k => el('option', {value: k, text: label(k)})));
    const iNote = el('input', {type: 'text', maxlength: 600, placeholder: 'Interviewer or note', 'aria-label': 'Interview note'});
    const add = el('button', {type: 'button', class: 'button', text: 'Add interview'});
    add.addEventListener('click', () => run(add, {action: 'add_interview', scheduled_for: when2.value, kind: kind.value, note: iNote.value}));
    interviews.append(el('div', {class: 'lc-row'}, when2, kind, iNote, add));
    nodes.push(interviews);

    const feedback = el('div', {class: 'lc-block'}, el('h4', {text: 'Feedback that improves future scoring'}));
    for (const item of data.feedback) feedback.append(el('p', {class: 'lc-history', text: when(item.recorded_at) + ' · ' + label(item.label) + (item.note ? ' · ' + item.note : '')}));
    const choice = el('select', {'aria-label': 'Feedback'}, labels.feedback.map(k => el('option', {value: k, text: label(k)})));
    const fNote = el('input', {type: 'text', maxlength: 600, placeholder: 'Optional note', 'aria-label': 'Feedback note'});
    const send = el('button', {type: 'button', class: 'button', text: 'Record feedback'});
    send.addEventListener('click', () => run(send, {action: 'feedback', label: choice.value, note: fNote.value}));
    feedback.append(el('div', {class: 'lc-row'}, choice, fNote, send));
    nodes.push(feedback);

    const history = el('details', {}, el('summary', {text: 'Status history (' + data.history.length + ')'}));
    for (const item of data.history) {
      history.append(el('p', {class: 'lc-history', text: when(item.occurred_at) + ' · ' + (item.from_status || 'new') + ' → ' + item.to_status +
        ' · ' + item.actor + ' via ' + item.source + (item.kind !== 'transition' ? ' · ' + label(item.kind) : '') + (item.reason ? ' · ' + item.reason : '')}));
    }
    nodes.push(history);
    holder.replaceChildren(...nodes);
  }

  for (const panel of document.querySelectorAll('.lifecycle')) {
    let loaded = false;
    panel.addEventListener('toggle', async () => {
      if (!panel.open || loaded) return;
      loaded = true;
      const holder = panel.querySelector('.lc-body');
      try {
        renderLifecycle(holder, panel.dataset.job, await getJSON('/api/application?job_key=' + encodeURIComponent(panel.dataset.job)));
      } catch (error) {
        loaded = false;
        holder.replaceChildren(el('p', {class: 'error', text: error.message}));
      }
    });
  }

  // The score breakdown is large, so it is fetched the first time it is opened. The server escapes every value.
  // Delegated, because posting evidence (with its breakdown toggle) is itself loaded on demand.
  document.addEventListener('toggle', async event => {
    const panel = event.target;
    if (!(panel instanceof HTMLDetailsElement) || !panel.matches('.fit-more[data-job]') || !panel.open
        || panel.dataset.loaded) return;
    panel.dataset.loaded = '1';
    const holder = panel.querySelector('.fit-more-body');
    try {
      const response = await fetch('/fit-detail?job_key=' + encodeURIComponent(panel.dataset.job));
      if (!response.ok) throw new Error('The score breakdown could not be loaded.');
      const parsed = new DOMParser().parseFromString(await response.text(), 'text/html');
      holder.replaceChildren(...parsed.body.childNodes);
    } catch (error) {
      delete panel.dataset.loaded;
      holder.replaceChildren(el('p', {class: 'error', text: error.message}));
    }
  }, true);

  // Candidate profile editor, generated from the field metadata the server publishes.
  const groupTitles = {roles: 'Roles and résumé tracks', companies: 'Companies', compensation: 'Compensation',
    location: 'Location and arrangement', employment: 'Employment type', seniority: 'Seniority', role_style: 'Architecture versus coding',
    industries: 'Industries', technical_strengths: 'Technical strengths', disqualifying_criteria: 'Disqualifying phrases',
    weights: 'Scoring weights', thresholds: 'Recommendation thresholds'};
  const getPath = (object, path) => path.split('.').reduce((value, part) => (value === undefined || value === null ? undefined : value[part]), object);
  const setPath = (object, path, value) => {
    const parts = path.split('.');
    let target = object;
    for (const part of parts.slice(0, -1)) target = target[part] = target[part] || {};
    target[parts[parts.length - 1]] = value;
  };
  function buildProfile(data) {
    const readers = [];
    const form = el('form', {class: 'profile-form', novalidate: true});
    const groups = new Map();
    for (const field of data.fields) {
      const group = field.path.split('.')[0];
      if (!groups.has(group)) groups.set(group, el('fieldset', {}, el('legend', {text: groupTitles[group] || group})));
      const box = el('div', {class: 'pf-field'});
      const id = 'pf-' + field.path.replace(/\./g, '-');
      const value = getPath(data.profile, field.path);
      const help = el('p', {class: 'pf-help', text: field.help});
      const heading = el('label', {for: id, text: field.label});
      if (field.type === 'bool') {
        const box1 = el('input', {type: 'checkbox', id});
        box1.checked = Boolean(value);
        box.append(el('div', {class: 'pf-bool'}, el('label', {for: id}, box1, ' ' + field.label)), help);
        readers.push(() => setPath(data.out, field.path, box1.checked));
      } else if (field.type === 'int' || field.type === 'number') {
        const input = el('input', {type: 'number', id, min: field.min, max: field.max, step: field.type === 'int' ? 1 : 'any'});
        input.value = value;
        box.append(heading, input, help);
        readers.push(() => setPath(data.out, field.path, input.value === '' ? null : Number(input.value)));
      } else if (field.type === 'enum') {
        const select = el('select', {id}, field.choices.map(c => el('option', {value: c, text: c})));
        select.value = value;
        box.append(heading, select, help);
        readers.push(() => setPath(data.out, field.path, select.value));
      } else if (field.type === 'text') {
        const input = el('input', {type: 'text', id, maxlength: field.max_length || 80});
        input.value = value;
        box.append(heading, input, help);
        readers.push(() => setPath(data.out, field.path, input.value));
      } else if (field.type === 'list' && field.item_kind === 'enum') {
        const checks = el('div', {class: 'pf-checks', role: 'group', 'aria-label': field.label});
        const boxes = field.choices.map(choice => {
          const check = el('input', {type: 'checkbox', value: choice});
          check.checked = value.includes(choice);
          checks.append(el('label', {}, check, ' ' + choice));
          return check;
        });
        box.append(heading, checks, help);
        readers.push(() => setPath(data.out, field.path, boxes.filter(c => c.checked).map(c => c.value)));
      } else if (field.type === 'list') {
        const area = el('textarea', {id, rows: Math.min(10, Math.max(3, value.length + 1)), 'aria-describedby': id + '-help'});
        area.value = value.join('\n');
        help.id = id + '-help';
        box.append(heading, area, help, el('p', {class: 'pf-help', text: 'One entry per line (up to ' + field.max_items + ').'}));
        readers.push(() => setPath(data.out, field.path, area.value.split('\n').map(s => s.trim()).filter(Boolean)));
      } else if (field.type === 'map' && field.keys) {
        const grid = el('div', {class: 'pf-map'});
        const inputs = {};
        for (const name of field.keys) {
          const cell = el('label', {text: name.replace(/_/g, ' ')});
          let input;
          if (field.value_kind === 'enum') input = el('select', {}, field.choices.map(c => el('option', {value: c, text: c})));
          else input = el('input', {type: 'number', min: field.min, max: field.max, step: field.value_kind === 'int' ? 1 : 'any'});
          input.value = value[name];
          inputs[name] = input;
          cell.append(input);
          grid.append(cell);
        }
        box.append(el('strong', {text: field.label}), grid);
        if (field.path === 'weights') {
          const total = el('span', {class: 'pf-total', role: 'status'});
          const update = () => { const sum = Object.values(inputs).reduce((a, i) => a + Number(i.value || 0), 0); total.textContent = 'Total ' + (Math.round(sum * 10) / 10) + ' (must be 100)'; total.className = 'pf-total ' + (Math.abs(sum - 100) <= 0.5 ? 'success' : 'error'); };
          const rescale = el('button', {type: 'button', class: 'button quiet', text: 'Rescale to 100'});
          rescale.addEventListener('click', () => { const sum = Object.values(inputs).reduce((a, i) => a + Number(i.value || 0), 0); if (sum > 0) for (const i of Object.values(inputs)) i.value = Math.round(1000 * Number(i.value || 0) / sum) / 10; update(); });
          grid.addEventListener('input', update); update();
          box.append(el('div', {class: 'lc-row'}, total, rescale));
        }
        box.append(help);
        readers.push(() => setPath(data.out, field.path, Object.fromEntries(Object.entries(inputs).map(([n, i]) => [n, i.value === '' ? null : (field.value_kind === 'enum' ? i.value : Number(i.value))]))));
      } else if (field.type === 'map') {
        const rows = el('div', {class: 'pf-rows'});
        const addRow = (name, level) => {
          const key = el('input', {type: 'text', 'data-role': 'key', maxlength: field.key_max_length, 'aria-label': 'Skill name'});
          key.value = name;
          const select = el('select', {'aria-label': 'Depth'}, field.choices.map(c => el('option', {value: c, text: c})));
          select.value = level;
          const remove = el('button', {type: 'button', class: 'button quiet', text: 'Remove'});
          const row = el('div', {class: 'lc-row'}, key, select, remove);
          remove.addEventListener('click', () => row.remove());
          rows.append(row);
        };
        for (const [name, level] of Object.entries(value)) addRow(name, level);
        const add = el('button', {type: 'button', class: 'button', text: 'Add a skill'});
        add.addEventListener('click', () => addRow('', field.choices[0]));
        box.append(el('strong', {text: field.label}), rows, add, help);
        readers.push(() => setPath(data.out, field.path, Object.fromEntries([...rows.children].map(r => [r.querySelector('[data-role=key]').value.trim(), r.querySelector('select').value]).filter(([n]) => n))));
      }
      groups.get(group).append(box);
    }
    for (const fieldset of groups.values()) form.append(fieldset);
    const status = el('p', {role: 'status'});
    const submit = el('button', {type: 'submit', class: 'button primary', text: 'Save profile and re-score postings'});
    form.append(el('div', {class: 'lc-row'}, submit), status);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      data.out = {version: data.profile.version};
      for (const read of readers) read();
      submit.disabled = true; status.textContent = 'Saving…'; status.className = '';
      try {
        const result = await postJSON('/api/profile', {profile: data.out});
        stale = true;
        status.textContent = result.message; status.className = 'success';
      } catch (error) {
        status.textContent = error.message; status.className = 'error';
      } finally { submit.disabled = false; }
    });
    return form;
  }
  let profileLoaded = false;
  async function loadProfile() {
    const holder = document.getElementById('profile-editor');
    if (profileLoaded || !holder || location.hash !== '#profile') return;
    profileLoaded = true;
    try { holder.replaceChildren(buildProfile(await getJSON('/api/profile'))); }
    catch (error) { profileLoaded = false; holder.replaceChildren(el('p', {class: 'error', text: error.message})); }
  }
  window.addEventListener('hashchange', loadProfile);
  loadProfile();

  for (const button of document.querySelectorAll('.apply-calibration')) {
    button.addEventListener('click', async () => {
      const out = document.getElementById('calibration-result');
      if (!window.confirm('Apply the proposed weights to your candidate profile and re-score the saved postings?')) return;
      button.disabled = true;
      try { out.textContent = ' ' + (await postJSON('/api/calibration', {fingerprint: button.dataset.fingerprint})).message; out.className = 'success'; stale = true; }
      catch (error) { out.textContent = ' ' + error.message; out.className = 'error'; button.disabled = false; }
    });
  }
})();
"""
