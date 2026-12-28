"""The "Platform coverage" section: what Northstar can and cannot see on LinkedIn, Indeed, Google and Meta.

Takes the rows from ``platform_sources.report`` and returns HTML. Every value is escaped with
``northstar_panels.esc``; links are emitted only for https URLs. The wording is deliberate: email alerts are leads
the platform chose to send, never a search of the platform, and the section says so for each one.
"""

from northstar_panels import esc, local_time

PILL = {"direct": "succeeded", "indirect": "deferred", "partial": "deferred", "unavailable": "failed",
        "failed": "failed"}
QUALITY = {"primary": "primary source", "secondary": "secondary source (not official)",
           "search snippet": "search snippet only (page not readable)"}
PLAN_ROWS = 5


def _list(items, empty=""):
    rows = "".join(f"<li>{esc(item)}</li>" for item in items or [] if item)
    return f"<ul>{rows}</ul>" if rows else (f'<p class="muted">{esc(empty)}</p>' if empty else "")


def _link(url, text):
    safe = isinstance(url, str) and url.startswith("https://") and not any(ch in url for ch in " \t\r\n<>\"'")
    return f'<a href="{esc(url)}" rel="noopener noreferrer">{esc(text)}</a>' if safe else esc(text)


def _evidence(items, read_on):
    rows = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        quality = QUALITY.get(item.get("quality"), "unclassified")
        rows.append(f"<li>{_link(item.get('url'), item.get('url'))}<br><small>Read {esc(item.get('read_on') or read_on)}"
                    f" · {esc(quality)}</small><br>{esc(item.get('finding'))}</li>")
    return f"<ul>{''.join(rows)}</ul>" if rows else '<p class="muted">No sources recorded.</p>'


def _counts(row):
    if not row.get("jobs_seen") and not row.get("duplicates_removed"):
        return '<p class="muted">No roles from this platform reached the latest report.</p>'
    return (f"<p>{esc(row['jobs_seen'])} role(s) reached the latest report: {esc(row['validated'])} confirmed on the "
            f"employer's own posting, {esc(row['unverified'])} not found there, {esc(row['employer_unknown'])} with an "
            f"employer Northstar does not know, {esc(row['board_unavailable'])} whose employer board could not be "
            f"read. {esc(row['duplicates_removed'])} duplicate copy(ies) were removed "
            f"({esc(row['duplicates_against_employer'])} in favour of the employer's own page).</p>")


def _plan(plan):
    if not plan:
        return ""
    create = "".join(f"<li>{esc(item.get('query'))} — {esc(item.get('location'))}</li>"
                     for item in plan.get("to_create", [])[:PLAN_ROWS])
    limit = (f"{plan.get('limit')} saved searches (documented)" if plan.get("limit_documented")
             else f"{plan.get('limit')} saved searches (assumed; the platform does not publish a limit)")
    return ('<h4>Alert coverage plan</h4>'
            f"<p>{esc(plan.get('saved'))} saved search(es) identified against a cap of {esc(limit)}. "
            f"{esc(len(plan.get('existing', [])))} of {esc(plan.get('targets'))} target searches already exist.</p>"
            + (f"<p>Create next, within the cap:</p><ul>{create}</ul>" if create else "")
            + _list(plan.get("notes")))


def _row(row):
    access = row.get("access") if row.get("access") in PILL else "unavailable"
    direct = row.get("direct") or {}
    mandatory = " <small>(required source)</small>" if row.get("mandatory") else ""
    if direct.get("access") == "direct":
        direct_line = "Direct: an authorised feed you configured ran this cycle."
    elif direct.get("configured"):
        direct_line = "Direct: an authorised feed is configured but did not give a complete result this cycle."
    else:
        direct_line = f"Direct: not available. {row.get('direct_reason') or ''}"
    last = row.get("last_alert")
    return (
        f'<div class="card" id="platform-{esc(row.get("id"))}"><h3>{esc(row.get("name"))}{mandatory} '
        f'<span class="pill {PILL[access]}">{esc(row.get("label"))}</span></h3>'
        f'<p>{esc(row.get("notice"))}</p>'
        f'<p>{esc(direct_line)}</p>'
        f'<p class="muted">{esc(row.get("alerts_seen", 0))} alert email(s) stored · '
        f'{esc(row.get("saved_searches_seen", 0))} saved search(es) identified · '
        f'newest alert {esc(local_time(last) if last else "never")} · '
        f'last scan {esc(local_time(row.get("last_indirect_ingest")) if row.get("last_indirect_ingest") else "never")}</p>'
        + (f'<div class="notice attention"><strong>Needs attention</strong>{_list(row.get("issues"))}</div>'
           if row.get("issues") else "")
        + _counts(row) + _plan(row.get("coverage_plan"))
        + "<details><summary>Why, and what would change it</summary>"
        + "<h4>Limitations</h4>" + _list(row.get("limitations"))
        + "<h4>What would upgrade this</h4>" + _list(row.get("upgrade"))
        + "<h4>Evidence</h4>" + _evidence(row.get("evidence"), row.get("read_on"))
        + "</details></div>")


def render_platforms(rows):
    rows = [row for row in rows or [] if isinstance(row, dict)]
    if not rows:
        return ('<section id="platform-coverage" class="section"><h2>Platform coverage</h2>'
                '<p class="muted">Platform access has not been assessed yet.</p></section>')
    required = [row for row in rows if row.get("mandatory")]
    searched = [row["name"] for row in required if (row.get("direct") or {}).get("access") == "direct"]
    if searched:
        lead = (f"{', '.join(esc(name) for name in searched)} ran through an authorised feed you configured. "
                "Any other platform below is covered only by the email alerts it sends you.")
    else:
        names = " and ".join(esc(row.get("name")) for row in required) or "These platforms"
        lead = (f"Northstar does not search {names}. Neither offers an individual a permitted search, so the only "
                "coverage is the job-alert emails each sends to your inbox. Those are leads the platform chose to "
                "send, not a search of the platform: a role it did not email is invisible here.")
    return ('<section id="platform-coverage" class="section"><h2>Platform coverage</h2>'
            f'<p class="lead">{lead}</p>'
            '<p class="muted">Add a role you found on any of these sites by pasting its description: '
            '<code>python platform_sources.py --import-file posting.txt --url &lt;link&gt;</code>. '
            'Nothing is fetched. The next search run screens it and checks it against the employer\'s own posting; '
            'without a link it is kept but not screened.</p>'
            '<div class="grid">' + "".join(_row(row) for row in rows) + '</div></section>')
