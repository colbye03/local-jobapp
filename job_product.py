#!/usr/bin/env python3
"""Persist private, evidence-labeled job-search runs on the mini PC."""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import tempfile
import threading
from urllib.parse import quote, urlsplit
import zipfile
from xml.etree import ElementTree

import applied_jobs
import candidate_profile
import discovery_metrics
import discovery_recovery
import employer_registry
import gmail_reader
import job_alerts
import job_fit
import job_results
import job_search_agent
import job_validation
import lifecycle_sync
import local_inference
import model_review
import platform_sources
import source_watermarks

ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / "search-history.sqlite3"
LATEST = ROOT / "latest-search.json"
LOCK = ROOT / "search.lock"
REVIEWS = ROOT / "job-reviews.json"
MAX_MODEL_REVIEWS_PER_CYCLE = 5
DUPLICATE_EXAMPLES = 20
DISCOVERY_MARKDOWN_ROWS = 30


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def exclusive_run(path):
    import fcntl

    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another job search is already running.") from exc
        yield
    finally:
        os.close(fd)


def open_database(path):
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            job_key TEXT PRIMARY KEY,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY,
            started_at TEXT NOT NULL,
            completed_at TEXT NOT NULL,
            status TEXT NOT NULL,
            report TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS model_reviews (
            job_key TEXT PRIMARY KEY,
            input_hash TEXT NOT NULL,
            attempted_at TEXT NOT NULL,
            quotes TEXT,
            error TEXT
        );
    """)
    return connection


FULL_REPORT_DAYS, FULL_REPORT_RUNS = 7, 8


def compact_report(report):
    """What old history keeps: each job's identity and verdict, and each source's outcome."""
    jobs = []
    for job in report.get("jobs", []):
        fit = job.get("fit") or {}
        pay = (job.get("validation") or {}).get("pay") or {}
        jobs.append({**{key: job.get(key) for key in ("job_key", "title", "company", "location", "url", "source",
                                                      "recommendation", "new_since_previous_run")},
                     "provisional": fit.get("provisional"), "fit_total": fit.get("total"),
                     "pay": [pay.get("low"), pay.get("high")]})
    coverage = {name: {key: item[key] for key in ("status", "matches", "kind") if key in item}
                for name, item in (report.get("source_coverage") or {}).items()}
    return {**{key: report.get(key) for key in ("format_version", "run_id", "started_at", "completed_at", "status",
                                                "run_scope", "counts")},
            "compacted": True, "source_coverage": coverage, "jobs": jobs}


def full_report_days(database):
    """Days that saved reports stay detailed; `retention.json` beside the database may set 1 to 90."""
    try:
        days = json.loads(Path(database).with_name("retention.json").read_text(encoding="utf-8"))["full_report_days"]
    except (OSError, ValueError, KeyError, TypeError):
        return FULL_REPORT_DAYS
    return days if type(days) is int and 1 <= days <= 90 else FULL_REPORT_DAYS


def compact_history(database, current_time=None):
    """Summarise old saved reports so the database stops growing by megabytes per run. No row is deleted."""
    cutoff = (datetime.fromisoformat(current_time or now()) - timedelta(days=full_report_days(database))).isoformat()
    with closing(open_database(database)) as connection, connection:
        old = connection.execute(
            "SELECT id FROM runs WHERE started_at < ? AND id NOT IN (SELECT id FROM runs ORDER BY id DESC LIMIT ?) "
            "AND json_valid(report) AND json_extract(report, '$.compacted') IS NULL",
            (cutoff, FULL_REPORT_RUNS)).fetchall()
        for (run_id,) in old:
            report = json.loads(connection.execute("SELECT report FROM runs WHERE id=?", (run_id,)).fetchone()[0])
            connection.execute("UPDATE runs SET report=? WHERE id=?",
                               (json.dumps(compact_report(report), ensure_ascii=False), run_id))
    return len(old)


def review_fingerprint(job):
    try:
        stat = model_review.MODEL.stat()
        model_revision = f"{stat.st_size}:{stat.st_mtime_ns}"
    except FileNotFoundError:
        model_revision = "model-not-found"
    content = json.dumps({
        "version": 1, "model": str(model_review.MODEL), "revision": model_revision,
        "schema": model_review.SCHEMA, "prompt": model_review.make_prompt(job),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def review_queue(connection, jobs):
    cached = {row[0]: row[1:] for row in connection.execute(
        "SELECT job_key, input_hash, attempted_at, quotes, error FROM model_reviews"
    )}
    pending = []
    reused = 0
    for job in jobs:
        if job["disposition"] != "HOLD" or not job.get("description"):
            continue
        fingerprint = review_fingerprint(job)
        entry = cached.get(job["job_key"])
        if entry and entry[0] == fingerprint and entry[2]:
            try:
                job["model_selected_quotes"] = model_review.validate_output(entry[2], job)
                reused += 1
                continue
            except ValueError:
                pass
        attempted_at = entry[1] if entry and entry[0] == fingerprint else ""
        pending.append((attempted_at, job, fingerprint))
    pending.sort(key=lambda item: item[0])
    return pending, reused


def markdown_text(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = html.escape(text, quote=False)
    return re.sub(r"([\\`*_{}\[\]<>#!|])", r"\\\1", text)


def markdown_url(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.port not in (None, 443) or any(ord(char) < 33 for char in value)):
            return ""
        return quote(value, safe=":/?&=%+;,~.-_")
    except (TypeError, ValueError):
        return ""


def discovery_lines(metrics):
    totals = metrics["totals"]
    lines = ["", "## Discovery", "",
             f"{totals['retrieved']} posting(s) retrieved from {len(metrics['sources'])} source(s): "
             f"{totals['rejected']} rejected with a recorded reason, {totals['duplicate']} duplicate(s), "
             f"{totals['evaluated']} evaluated, {totals['previously_applied']} previously applied, "
             f"{totals['qualified']} qualified, {totals['recommended']} recommended (fit {metrics['min_fit']} or higher).",
             ""]
    reasons = {}
    for row in metrics["sources"].values():
        for reason, count in (row.get("rejected_reasons") or {}).items():
            reasons[reason] = reasons.get(reason, 0) + count
    if reasons:
        lines.append("Rejections: " + "; ".join(
            f"{markdown_text(reason)} {count}" for reason, count in sorted(reasons.items(), key=lambda i: -i[1])) + ".")
        lines.append("")
    ranked = sorted(metrics["sources"].items(), key=lambda item: (-item[1]["retrieved"], item[0]))
    for name, row in ranked[:DISCOVERY_MARKDOWN_ROWS]:
        lines.append(f"- {markdown_text(name)} ({markdown_text(row.get('access_label') or 'Not reported')}): "
                     f"{row['retrieved']} retrieved, {row['evaluated']} evaluated, {row['qualified']} qualified, "
                     f"{row['recommended']} recommended")
    if len(ranked) > DISCOVERY_MARKDOWN_ROWS:
        lines.append(f"- {len(ranked) - DISCOVERY_MARKDOWN_ROWS} more source(s) are in the dashboard.")
    flagged = [row for row in metrics["imbalance"]["rows"] if row["flag"]]
    if flagged:
        lines.extend(["", "Employers whose share of recommendations differs from their share of retrieved postings:"])
        for row in flagged[:DISCOVERY_MARKDOWN_ROWS]:
            lines.append(f"- {markdown_text(row['employer'])}: {row['retrieved_share']}% of retrieved, "
                         f"{row['recommended_share']}% of recommended ({markdown_text(row['flag'])})")
    return lines


def platform_lines(rows):
    lines = ["", "## LinkedIn, Indeed, Google and Meta coverage", ""]
    if not rows:
        lines.append("Platform access has not been assessed in this saved run.")
        return lines
    for row in rows:
        direct = row.get("direct") or {}
        lines.append(f"- {markdown_text(row.get('name'))}: {markdown_text(row.get('label'))}; "
                     f"{row.get('alerts_seen', 0)} alert email(s), {row.get('jobs_seen', 0)} role(s) in this report.")
        detail = (direct.get("detail") or row.get("direct_reason") or "").strip()
        lines.append(f"  - Direct access: {markdown_text(direct.get('access', 'unavailable'))}"
                     + (f" — {markdown_text(detail)}" if detail else ""))
        for issue in row.get("issues") or []:
            lines.append(f"  - {markdown_text(issue)}")
    return lines


def write_markdown(path, report):
    counts = report["counts"]
    lines = [
        "# Private job-search screening",
        "",
        f"Completed: {markdown_text(report['completed_at'])}",
        f"Scope: {markdown_text(report.get('run_scope', 'Saved search'))}",
        "",
        f"{counts.get('shortlist', 0)} shortlisted for review; {counts.get('needs_review', 0)} need more evidence; "
        f"{counts.get('excluded', 0)} excluded, including {counts['skip_confirmed_application']} prior applications.",
        "The shortlist is ordered by employer evidence, not a fit score or application recommendation.",
        "",
        "## Source coverage",
        "",
    ]
    for name, info in report["source_coverage"].items():
        issues = len(info.get("issues", []))
        lines.append(f"- {markdown_text(name)}: {markdown_text(info.get('status'))}; "
                     f"{info.get('matches', 0)} matches" + (f"; {issues} issue(s)" if issues else ""))
        if info.get("error"):
            lines.append(f"  - {markdown_text(info['error'])}")
        for issue in info.get("issues", []):
            lines.append(f"  - {markdown_text(issue)}")
    lines.extend(["", "## Agent status", ""])
    for stage in report.get("cycle_stages", []):
        lines.append(f"- {markdown_text(stage.get('name'))}: {markdown_text(stage.get('status'))}"
                     + (f" - {markdown_text(stage['detail'])}" if stage.get("detail") else ""))
    model = report.get("model_agent")
    if model:
        lines.append(f"- Local model: {model['completed']} new reviews, {model.get('reused', 0)} reused, "
                     f"{model.get('remaining', 0)} remaining; {len(model.get('failures', []))} failures.")
    lines.extend(["", "## Job-family screening coverage", ""])
    for family, info in report.get("job_family_coverage", {}).items():
        lines.append(f"- {markdown_text(family)}: {info['matches']} discovered lead(s). "
                     "This is not proof of comprehensive source coverage.")
    discovery = (report.get("discovery") or {}).get("metrics")
    if discovery:
        lines.extend(discovery_lines(discovery))
    employer_discovery = (report.get("discovery") or {}).get("employer_discovery") or {}
    if employer_discovery:
        lines.extend(["", "## Employer registry discovery", ""])
        if employer_discovery.get("error"):
            lines.append(f"- Additional employer discovery failed: {markdown_text(employer_discovery['error'])}.")
        elif employer_discovery.get("available"):
            lines.append(f"- {employer_discovery.get('probed', 0)}/{employer_discovery.get('budget', 0)} "
                         f"bounded board probes; {len(employer_discovery.get('found') or [])} new board(s) found "
                         "and saved as unverified.")
            if employer_discovery.get("aborted"):
                lines.append(f"- {markdown_text(employer_discovery['aborted'])}")
        else:
            lines.append("- Additional employer discovery is unavailable.")
    lines.extend(platform_lines(report.get("platform_sources", [])))
    lines.extend(["", "## Screening leads", ""])
    for job in report["jobs"]:
        lines.extend([
            f"### {markdown_text(job['title'])} - {markdown_text(job['company'])}",
            "",
            f"- Status: {markdown_text(job['disposition'])}; application history: "
            f"{markdown_text(job['application_status'])}",
            f"- Location: {markdown_text(job.get('location'))}",
            f"- Base pay: {markdown_text(job.get('salary_status'))}",
            f"- Source: {markdown_text(job.get('source'))}",
        ])
        url = markdown_url(job.get("url"))
        if url:
            lines.append(f"- [Open job posting]({url})")
        screened = job.get("validation")
        if screened:
            lines.append(f"- Screening bucket: {markdown_text(screened['lane'])}")
            if screened["exclusion"]:
                lines.append(f"- Excluded: {markdown_text(screened['exclusion'])}")
            for category in ("location", "pay"):
                evidence = screened[category]
                lines.append(f"- {category.capitalize()}: {markdown_text(evidence['detail'])}"
                             + (f" Evidence: {markdown_text(evidence['evidence'])}" if evidence["evidence"] else ""))
            for requirement in screened["requirements"]["required"][:4]:
                lines.append(f"- Employer qualification: {markdown_text(requirement)}")
        for comparison in job.get("resume_evidence", []):
            coverage = comparison.get("keyword_evidence_coverage", {})
            percent = coverage.get("percent")
            ratio = f"{coverage.get('matched', 0)}/{coverage.get('recognized', 0)}"
            measured = "not measured" if percent is None else f"{percent}%"
            missing = ", ".join(comparison.get("not_found_in_document", [])) or "none"
            lines.append(
                f"- Keyword evidence only — {markdown_text(comparison.get('document'))}: "
                f"{ratio} recognized terms ({measured}); not a fit or qualification score. "
                f"Terms not found in this document: {markdown_text(missing)}."
            )
        notes = job.get("model_selected_quotes")
        if notes:
            lines.append("- Model-selected excerpts are verbatim source text, not independently verified claims:")
            for text in notes.get("job_quotes", []):
                lines.append(f"  - Job: {markdown_text(text)}")
            for text in notes.get("resume_quotes", []):
                lines.append(f"  - Resume: {markdown_text(text)}")
        lines.append("")
    alerts = report.get("job_alerts", [])
    lines.extend(["## Unverified job-alert email links", ""])
    if not alerts:
        lines.extend(["No direct links are available from the saved alert scan.", ""])
    for item in alerts:
        url = markdown_url(item.get("url"))
        label = markdown_text(item.get("label") or item.get("source") or "Job alert")
        lines.append(f"- [{label}]({url}) - HOLD, posting details and eligibility unverified." if url
                     else f"- {label} - link unavailable.")
    lines.extend(["", "## Important limitations", ""])
    lines.extend(f"- {markdown_text(item)}" for item in report["coverage_limitations"])
    fd, temporary = tempfile.mkstemp(prefix=".screening-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write("\n".join(lines) + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def fit_context(resumes=None):
    """(profile, verified corpus, reason) for fit scoring; the reason is None when scoring is possible."""
    try:
        return candidate_profile.load(), job_fit.cached_corpus(resumes or ROOT / "resumes"), None
    except candidate_profile.ProfileError:
        return None, [], "The candidate profile is invalid; correct it before fit can be scored."
    except job_fit.CorpusError as error:
        return None, [], f"{error} Fit needs a verified career corpus."
    except (OSError, ValueError):
        return None, [], "The candidate profile or résumé directory could not be read."


def score_fit(job, context):
    profile, corpus, reason = context
    status = job["application_status"]
    try:
        fit = (job_fit.unavailable(reason, status, profile) if reason
               else job_fit.evaluate(job, profile, corpus, status))
    except Exception as error:  # a scoring defect must never abort a search run
        fit = job_fit.unavailable(f"Fit scoring failed unexpectedly ({type(error).__name__}).", status, profile)
    job["fit"], job["recommendation"] = fit, fit["recommendation"]


def ledger_with_lifecycle(ledger, database):
    """Include lifecycle positives in this screening snapshot without rewriting either store."""
    keys = lifecycle_sync.applied_keys(lifecycle_sync.database_path(database))
    missing = keys - applied_jobs.recorded_keys(ledger)
    return {**ledger, "confirmed": [*ledger.get("confirmed", []),
                                     *({"job_key": key} for key in sorted(missing))]}


def history_aliases():
    problems = []
    entries = employer_registry.load(problems=problems)
    if problems:
        print("Employer alias registry is incomplete; negative application history remains unverified.", file=sys.stderr)
    return entries, problems


SCREEN_LIMIT_SECONDS = 20


class ScreeningTimeout(BaseException):
    """BaseException so the scorer's catch-all cannot swallow the time limit."""


@contextmanager
def screening_limit(seconds):
    """Interrupt one posting that stalls screening (POSIX main thread only; regex matching honours signals)."""
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        yield
        return

    def expired(*_):
        raise ScreeningTimeout

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def apply_screening(job, candidate_data, ledger, review, checked_at, context=None, aliases=None):
    context = context or fit_context()
    job.pop("screening_timeout", None)
    try:
        with screening_limit(SCREEN_LIMIT_SECONDS):
            _screen_posting(job, candidate_data, ledger, review, checked_at, context, aliases)
        return
    except ScreeningTimeout:
        print(f"Screening exceeded {SCREEN_LIMIT_SECONDS} s; flagged for manual review: {job.get('url')}",
              file=sys.stderr)
    # One posting must not stop the run: screen its headline only and never recommend it automatically.
    description = job.get("description", "")
    job["description"] = ""
    try:
        _screen_posting(job, candidate_data, ledger, review, checked_at, context, aliases)
    finally:
        job["description"] = description
    job["screening_timeout"] = True
    job["validation"]["posting_digest"] = job_validation.posting_digest(job)
    fit = job_fit.unavailable("Screening this posting took too long; open it and review it manually.",
                              job["application_status"], context[0])
    job["fit"], job["recommendation"] = fit, fit["recommendation"]


def _screen_posting(job, candidate_data, ledger, review, checked_at, context, aliases):
    candidates, role_evidence = candidate_data.get("candidates", []), ledger.get("role_evidence", [])
    if review.get("application") == "user_not_applied" and review.get("reviewed_evidence"):
        entries = (aliases if aliases is not None else history_aliases())[0]
        exact = {message for message, named in
                 applied_jobs.evidence_matches(job, candidates, role_evidence, entries).items() if named}
        candidates, role_evidence = applied_jobs.without_messages(
            candidates, role_evidence, set(review["reviewed_evidence"]) - exact)
    application = job_search_agent.application_status(
        job, candidates, applied_jobs.recorded_keys(ledger), role_evidence,
    )
    if applied_jobs.review_confirms_application(review):
        application = "confirmed"
    elif application == "unknown":
        entries, problems = aliases if aliases is not None else history_aliases()
        if (applied_jobs.candidate_matches_with_aliases(candidates, job, entries)
                or applied_jobs.matching_role_evidence_with_aliases(job, role_evidence, entries)):
            application = "possible"
        elif not problems and review.get("application") == "user_not_applied":
            application = review["application"]
    job.pop("application_evidence", None)
    if application in {"unknown", "possible"} and not review.get("application"):
        entries = (aliases if aliases is not None else history_aliases())[0]
        if message := applied_jobs.confirmation_receipt(job, candidates, entries):
            application, job["application_evidence"] = "confirmed", message
    job["application_status"] = application
    job["validation"] = job_validation.screen(job, review, context[0])
    pay = job["validation"]["pay"]
    band = job_validation.pay_band(pay)
    job["salary_status"] = f"{band}. {pay['detail']}" if band else pay["detail"]
    job["salary_excerpt"] = pay["evidence"]
    job["disposition"] = "SKIP" if job["validation"]["exclusion"] else "HOLD"
    job["screened_at"] = checked_at
    if review:
        job["user_review"] = {key: review[key] for key in ("flag", "note", "updated_at", "location_confirmed")
                              if key in review}
    score_fit(job, context)


def fit_sort_key(job):
    """Lane first (never reordered), then higher fit, then the existing arrangement/pay ordering."""
    priority = job_validation.priority(job)
    total = (job.get("fit") or {}).get("total")
    return priority[0], -(total if isinstance(total, int) else -1), *priority[1:-2]


def update_screening_summary(report, context=None):
    jobs = report["jobs"]
    context = context or fit_context()
    if context[2] is None:
        try:
            job_fit.refresh_duplicates(jobs, context[0], context[1])
        except Exception:  # duplicate flags are advisory; never abort the run
            pass
    jobs.sort(key=fit_sort_key)
    report["counts"].update({
        "hold": sum(job["disposition"] == "HOLD" for job in jobs),
        "skip_confirmed_application": sum(job["application_status"] == "confirmed" for job in jobs),
        **{lane: sum(job["validation"]["lane"] == lane for job in jobs)
           for lane in ("shortlist", "needs_review", "excluded")},
        "fit": job_fit.summarize(jobs),
    })
    discovery = report.get("discovery")
    if isinstance(discovery, dict):
        discovery["metrics"] = discovery_metrics.compute(jobs, report.get("source_coverage"),
                                                         discovery.get("duplicates"))


def discovery_block(details, coverage):
    """The additive ``report["discovery"]`` block from what ``scan`` reported about the run."""
    details = details or {}
    records = [record for record in details.get("duplicates") or [] if isinstance(record, dict)]
    names = [name for name, item in coverage.items() if item.get("kind") != "family"]
    result = {
        "plan": details.get("plan") or {},
        "registry": details.get("registry") or {},
        "validation": details.get("validation") or {},
        "duplicates": {**discovery_metrics.duplicate_summary(records, names),
                       "examples": records[:DUPLICATE_EXAMPLES]},
        "employer_discovery": details.get("employer_discovery") or {},
    }
    if "execution" in details:
        result["execution"] = details["execution"]
    return result


def add_alert_coverage(coverage, source, store, cycle_data):
    """Represent alert email coverage as indirect, and surface the latest scan failure explicitly."""
    entry = job_alerts.coverage_entry(store, name=source)
    stages = (cycle_data or {}).get("stages", [])
    latest = next((stage for stage in reversed(stages) if stage.get("name") == "gmail_alerts"), None)
    if latest and latest.get("status") in {"failed", "deferred"}:
        has_saved_scan = bool((store or {}).get("last_scan"))
        entry["status"] = "partial" if has_saved_scan else (
            "failed" if latest.get("status") == "failed" else "deferred")
        entry["access"] = "partial" if has_saved_scan else (
            "failed" if latest.get("status") == "failed" else "unavailable")
        entry.setdefault("issues", []).append(
            f"Latest alert scan {latest['status']}: {latest.get('detail', 'No details')}")
    elif not (store or {}).get("last_scan"):
        entry["status"] = "not connected"
        entry["access"] = "unavailable"
    coverage[source] = entry


def record_registry_health(coverage):
    """Update board health only after the run's report files have been durably written."""
    registry = job_search_agent.optional_module("employer_registry")
    if registry is None or not callable(getattr(registry, "record_health", None)):
        return
    try:
        changed = registry.record_health(coverage)
    except Exception as exc:
        print(f"Employer registry health update failed ({type(exc).__name__}).", file=sys.stderr)
        return
    if changed:
        print(f"Employer registry health changed for {len(changed)} board(s).", file=sys.stderr)


def add_platform_coverage(report, coverage, alert_data, alert_stores, marks):
    """Attach the explicit platform-access assessment to the saved report."""
    report["platform_sources"] = platform_sources.report(
        coverage=coverage,
        alert_stores=[{**(alert_data or {}), "_source_name": job_alerts.SOURCE}]
        + [store for store in alert_stores if store.get("_source_name") != job_alerts.SOURCE],
        jobs=report.get("jobs", []),
        duplicates=(report.get("discovery") or {}).get("duplicates", {}).get("examples", []),
        watermarks=platform_sources.alert_watermarks(db=marks),
    )


def scan_windows(started, database):
    """Each known source's own recovery window, so one source's outage never changes another's search window."""
    names = list(source_watermarks.snapshot(started, db=database))
    return source_watermarks.recovery_windows(names, started, db=database)


def match_alert_postings(leads, jobs):
    """Mark employer postings a job alert also surfaced; returns the leads that match no retrieved posting."""
    by_company = {}
    for job in jobs:
        by_company.setdefault(employer_registry.name_key(job.get("company") or ""), []).append(job)
    unmatched = {}
    for url, lead in leads.items():
        company = employer_registry.name_key(lead.get("company") or "")
        matches = [job for job in by_company.get(company, []) if job_alerts.same_posting(lead, job)] if company else []
        for job in matches:
            job["alert_matches"] = list(dict.fromkeys(job.get("alert_matches", []) + [lead.get("source") or "email"]))
        if not matches:
            unmatched[url] = lead
    return unmatched


def prepare_report(jobs, coverage, candidate_data, ledger, started, finished, known_keys, alert_data=None,
                   cycle_data=None, reviews=None, discovery=None, employer_alerts=None):
    candidates = candidate_data.get("candidates", [])
    confirmed = applied_jobs.recorded_keys(ledger)
    role_evidence = ledger.get("role_evidence", [])
    results = []
    context = fit_context()
    aliases = history_aliases()
    for source_job in jobs:
        job = dict(source_job)
        key = applied_jobs.job_key(job["url"]) or job["url"]
        if key != job["url"] and (job["url"] in known_keys or job["url"] in (reviews or {})
                                  or job["url"] in confirmed):
            key = job["url"]  # keep history saved before this platform had a requisition key
        job.update({
            "job_key": key,
            "new_since_previous_run": key not in known_keys,
        })
        apply_screening(job, candidate_data, ledger, (reviews or {}).get(key, {}), finished, context, aliases)
        results.append(job)
    successful = sum(
        item.get("kind") != "family"
        and (item.get("status") == "searched" or item.get("matches", 0) > 0)
        for item in coverage.values()
    )
    family_coverage = {
        name.removeprefix("Job family: "): {
            "status": item["status"],
            "matches": item.get("matches", 0),
            "notice": item.get("notice", ""),
        }
        for name, item in coverage.items() if item.get("kind") == "family"
    }
    screened = {job["job_key"] for job in results} | {job["url"] for job in results}
    alert_leads = {}
    for store in (alert_data, employer_alerts):
        for message in (store or {}).get("messages", {}).values():
            for link in message.get("links", []):
                url = link["url"]
                if url in screened or applied_jobs.job_key(url) in screened:
                    continue  # already screened as a job above
                alert_leads[url] = {
                    **link, "email_subject": message.get("subject", ""), "email_date": message.get("date", ""),
                    "message_id": message["id"], "disposition": "HOLD",
                }
    found_leads = len(alert_leads)
    alert_leads = match_alert_postings(alert_leads, results)
    report = {
        "format_version": 1,
        "started_at": started,
        "completed_at": finished,
        "status": "partial" if any(item.get("kind") != "family" and item.get("status") != "searched"
                                   for item in coverage.values())
                  else "screening",
        "source_coverage": {name: item for name, item in coverage.items() if item.get("kind") != "family"},
        "job_family_coverage": family_coverage,
        "coverage_limitations": [
            "The evidence shortlist is not an APPLY or MAYBE recommendation, a fit score, or a claim of complete coverage.",
            "Direct LinkedIn and Indeed job-board searches are not connected. Gmail alert links are unverified leads, not complete board coverage.",
            "Google and Meta dedicated searches are not yet integrated.",
            "Apple uses bounded public careers searches; home-office designation and Texas eligibility require verification.",
            "Snowflake uses a title-filtered public careers sitemap; completeness and remote eligibility require verification.",
            "AWS uses bounded public search queries; source results may omit relevant roles.",
            "Job-family counts classify retrieved titles only and do not demonstrate comprehensive family coverage.",
            "Remote eligibility, posting activity, compensation, travel, interview expectations and qualifications require review.",
            "The Gmail queries and application evidence are incomplete; an unmatched posting may still have been applied to.",
            "Remotive listings are delayed by 24 hours and must retain attribution and their Remotive link.",
            "Discovery is candidate-driven: a retrieved posting is dropped before qualification only for a recorded "
            "reason, and a source that could not be read in full is reported as partial, failed or unavailable, never as searched.",
            "Employers that are neither configured sources nor in the employer registry are not searched.",
        ],
        "application_history": {
            "candidate_messages": len(candidates),
            "truncated_queries": candidate_data.get("truncated_queries", []),
            "confirmed_requisitions": len(confirmed),
            "role_level_evidence": len(role_evidence),
            "recent_scan": candidate_data.get("recent_scan"),
        },
        "job_alerts": list(alert_leads.values()),
        "alert_scan": (alert_data or {}).get("last_scan"),
        "cycle_stages": (cycle_data or {}).get("stages", []),
        "counts": {
            "leads_after_source_filters_and_exact_deduplication": len(results),
            "new_since_previous_run": sum(job["new_since_previous_run"] for job in results),
            "sources_with_results_or_successful_response": successful,
            "alert_leads_matched_to_postings": found_leads - len(alert_leads),
        },
        "jobs": results,
    }
    if discovery is not None:
        report["discovery"] = discovery_block(discovery, coverage)
    update_screening_summary(report, context)
    return report


def save_report_update(report, latest, database):
    job_results.observe_report(report, lifecycle_sync.database_path(database))
    with closing(open_database(database)) as connection, connection:
        run_id = report.get("run_id")
        if run_id is not None:
            connection.execute(
                "UPDATE runs SET report=? WHERE id=?",
                (json.dumps(report, ensure_ascii=False), run_id),
            )
    gmail_reader.write_private_json(latest, report)
    write_markdown(latest.with_suffix(".md"), report)


def refresh_saved_resume_evidence(latest=LATEST, database=DATABASE, lock=LOCK):
    """Refresh local keyword comparisons after a source resume is imported."""
    os.umask(0o077)
    with exclusive_run(lock):
        with latest.open(encoding="utf-8") as handle:
            report = json.load(handle)
        paragraphs = job_search_agent.resume_paragraphs(ROOT / "resumes")
        for job in report.get("jobs", []):
            job["resume_evidence"] = job_search_agent.evidence_by_resume(job, paragraphs)
        report["resume_comparison_updated_at"] = now()
        save_report_update(report, latest, database)
        return report


def rescreen_saved(latest=LATEST, database=DATABASE, lock=LOCK):
    """Reapply local evidence rules without contacting employers or Gmail."""
    os.umask(0o077)
    with exclusive_run(lock):
        with latest.open(encoding="utf-8") as stream:
            report = json.load(stream)
        candidate_data = applied_jobs.read_json(applied_jobs.CANDIDATES, {"candidates": []})
        ledger = ledger_with_lifecycle(applied_jobs.read_json(applied_jobs.LEDGER, {"confirmed": []}), database)
        reviews = applied_jobs.read_json(REVIEWS, {})
        checked_at = now()
        context = fit_context()
        aliases = history_aliases()
        for job in report["jobs"]:
            apply_screening(job, candidate_data, ledger, reviews.get(job["job_key"], {}), checked_at, context, aliases)
        report["rescreened_at"] = checked_at
        update_screening_summary(report, context)
        if isinstance(report.get("discovery"), dict) and report["discovery"].get("metrics"):
            source_watermarks.guarded(
                discovery_metrics.record, report["discovery"]["metrics"], report["started_at"],
                report["completed_at"], db=Path(database).with_name(source_watermarks.DATABASE.name))
        save_report_update(report, latest, database)
        return report


def sync_lifecycle(report, ledger, reviews, database):
    """Mirror the saved report into the application lifecycle. A problem here never fails the search run."""
    try:
        watchlist = applied_jobs.read_json(ROOT / "watchlist.json", {})
    except (OSError, ValueError):
        watchlist = {}
    try:
        target = lifecycle_sync.database_path(database)
    except (OSError, ValueError, TypeError) as exc:
        print(f"Lifecycle sync skipped ({type(exc).__name__}).", file=sys.stderr)
        return
    lifecycle_sync.guarded_sync(report, ledger, reviews, watchlist, db=target)


def run(database=DATABASE, latest=LATEST, lock=LOCK, employers_only=False, watermarks=None):
    os.umask(0o077)
    with exclusive_run(lock):
        started = now()
        marks = watermarks or Path(database).with_name(source_watermarks.DATABASE.name)
        with closing(open_database(database)) as connection:
            cutoff = (datetime.fromisoformat(started) - timedelta(hours=24)).isoformat()
            remotive_attempts = connection.execute("""
                SELECT COUNT(*) FROM runs
                WHERE started_at >= ?
                  AND json_extract(report, '$.source_coverage.Remotive.status') IN ('searched', 'failed')
            """, (cutoff,)).fetchone()[0]
            previous = connection.execute("SELECT completed_at, report FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        try:
            previous_jobs = json.loads(previous[1]).get("jobs", []) if previous else []
        except (ValueError, AttributeError):
            previous_jobs = []
        remotive_deferred = (
            "Employer-only refresh; no Remotive request." if employers_only else
            "Four recent Remotive requests; deferred to respect the published usage guidance."
            if remotive_attempts >= 4 else ""
        )
        details = {}
        windows = source_watermarks.guarded(scan_windows, started, marks, default={})
        job_search_agent.progress("phase:scan")
        jobs, coverage = job_search_agent.scan(
            remotive_deferred, details=details, windows=windows, checkpoint_database=marks)
        # Persist incomplete outcomes immediately; successful windows wait until the results and report are durable.
        unsuccessful_coverage = {
            name: item for name, item in coverage.items() if item.get("status") != "searched"
        }
        source_watermarks.guarded(
            source_watermarks.record_coverage, unsuccessful_coverage, started, now(),
            windows={name: (plan["start"], plan["end"]) for name, plan in windows.items()}, db=marks)
        if not any(item.get("status") == "searched" or item.get("matches", 0) > 0
                   for item in coverage.values()):
            raise RuntimeError("No job source completed successfully; previous report preserved.")
        # A failed source is never "zero jobs": its previously retrieved postings stay, flagged as carried forward.
        carried = source_watermarks.carry_forward(
            previous_jobs, jobs, coverage, previous[0] if previous else None,
            key=lambda item: applied_jobs.job_key(item["url"]) or item["url"])
        jobs = jobs + carried
        candidate_data = applied_jobs.read_json(applied_jobs.CANDIDATES, {"candidates": []})
        ledger = ledger_with_lifecycle(applied_jobs.read_json(applied_jobs.LEDGER, {"confirmed": []}), database)
        alert_data = applied_jobs.read_json(job_alerts.STORE, {"messages": {}})
        cycle_data = applied_jobs.read_json(ROOT / "cycle-status.json", {"stages": []})
        reviews = applied_jobs.read_json(REVIEWS, {})
        add_alert_coverage(coverage, job_alerts.SOURCE, alert_data, cycle_data)
        alert_stores = platform_sources.load_alert_stores()
        employer_alert_data = next(
            (store for store in alert_stores if store.get("_source_name") == job_alerts.EMPLOYER_SOURCE), None)
        add_alert_coverage(coverage, job_alerts.EMPLOYER_SOURCE,
                           employer_alert_data or {"messages": {}}, cycle_data)
        job_search_agent.progress("phase:screening")
        with closing(open_database(database)) as connection, connection:
            known = {row[0] for row in connection.execute("SELECT job_key FROM jobs")}
            report = prepare_report(jobs, coverage, candidate_data, ledger, started, now(), known, alert_data,
                                    cycle_data, reviews, discovery=details, employer_alerts=employer_alert_data)
            report["run_scope"] = "Employer-only refresh; saved Gmail evidence reused." if employers_only else "Scheduled workflow"
            report["carried_forward"] = {}
            for item in carried:
                name = item["carried_forward"]["source"]
                report["carried_forward"][name] = report["carried_forward"].get(name, 0) + 1
            queue, reused = review_queue(connection, report["jobs"])
            review_jobs = queue[:MAX_MODEL_REVIEWS_PER_CYCLE]
            failures = []
            completed = 0
            final_status = report["status"]
            report["status"] = "partial"
            report["model_agent"] = {
                "model": "Qwen2.5-3B-Instruct Q4_K_M",
                "requested": len(review_jobs), "completed": 0, "reused": reused,
                "remaining": len(queue), "failures": [],
                "notice": "Search results were saved before model review; review is not yet complete.",
            }
            for job in report["jobs"]:
                if job.get("carried_forward"):
                    continue
                connection.execute(
                    "INSERT INTO jobs(job_key, first_seen, last_seen) VALUES(?, ?, ?) "
                    "ON CONFLICT(job_key) DO UPDATE SET last_seen=excluded.last_seen",
                    (job["job_key"], started, report["completed_at"]),
                )
            job_results.observe_report(report, lifecycle_sync.database_path(database))
            cursor = connection.execute(
                "INSERT INTO runs(started_at, completed_at, status, report) VALUES(?, ?, ?, ?)",
                (started, report["completed_at"], report["status"],
                 json.dumps(report, ensure_ascii=False)),
            )
            report["run_id"] = cursor.lastrowid
            connection.execute("UPDATE runs SET report=? WHERE id=?",
                               (json.dumps(report, ensure_ascii=False), cursor.lastrowid))
            connection.commit()
            gmail_reader.write_private_json(latest, report)
            write_markdown(latest.with_suffix(".md"), report)
            job_search_agent.progress("phase:model_review")
            for _, job, fingerprint in review_jobs:
                try:
                    quotes = model_review.review(job, ROOT)
                    job["model_selected_quotes"] = model_review.validate_output(json.dumps(quotes), job)
                    connection.execute(
                        "INSERT OR REPLACE INTO model_reviews VALUES (?, ?, ?, ?, NULL)",
                        (job["job_key"], fingerprint, now(), json.dumps(quotes, ensure_ascii=False)),
                    )
                    completed += 1
                except (OSError, ValueError, RuntimeError) as exc:
                    job["model_draft_error"] = f"{type(exc).__name__}: {exc}"
                    failures.append(f"{job['job_key']}: {type(exc).__name__}: {exc}")
                    connection.execute(
                        "INSERT OR REPLACE INTO model_reviews VALUES (?, ?, ?, NULL, ?)",
                        (job["job_key"], fingerprint, now(), job["model_draft_error"]),
                    )
            report["model_agent"] = {
                "model": "Qwen2.5-3B-Instruct Q4_K_M",
                "requested": len(review_jobs),
                "completed": completed,
                "reused": reused,
                "remaining": len(queue) - len(review_jobs) + len(failures),
                "failures": failures,
                "notice": "Model-selected quotes are checked against source text and never change job dispositions.",
            }
            report["status"] = final_status
            connection.execute("UPDATE runs SET status=?,report=? WHERE id=?",
                               (report["status"], json.dumps(report, ensure_ascii=False), report["run_id"]))
        job_search_agent.progress("phase:save")
        gmail_reader.write_private_json(latest, report)
        write_markdown(latest.with_suffix(".md"), report)
        successful_coverage = {
            name: item for name, item in coverage.items() if item.get("status") == "searched"
        }
        successful_finished = now()
        source_watermarks.guarded(
            source_watermarks.record_coverage, successful_coverage, started, successful_finished,
            windows={name: (plan["start"], plan["end"]) for name, plan in windows.items()}, db=marks)
        watermark_at = now()
        report["source_watermarks"] = source_watermarks.guarded(
            source_watermarks.snapshot, watermark_at, db=marks, default={})
        report["operations"] = source_watermarks.guarded(
            source_watermarks.operations_summary, watermark_at, db=marks, default={"unavailable": True})
        add_platform_coverage(report, coverage, alert_data, alert_stores, marks)
        source_watermarks.guarded(discovery_metrics.record, report["discovery"]["metrics"], started,
                                  report["completed_at"], db=marks)
        save_report_update(report, latest, database)
        if details.get("recovery_checkpoint"):
            discovery_recovery.finish(marks, details["recovery_checkpoint"])
        job_search_agent.progress("phase:finalize")
        record_registry_health(coverage)
        sync_lifecycle(report, ledger, reviews, database)
        try:
            compact_history(database)
        except (sqlite3.Error, ValueError) as exc:
            print(f"Old report compaction skipped ({type(exc).__name__}).", file=sys.stderr)
        try:
            local_inference.sweep_stale_prompt_files(ROOT)
        except OSError as exc:
            print(f"Stale prompt-file sweep failed ({type(exc).__name__}).", file=sys.stderr)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--run", action="store_true", help="Run one private screening pass")
    modes.add_argument("--rescreen-saved", action="store_true", help="Reapply current rules to saved postings")
    parser.add_argument("--employers-only", action="store_true", help="Refresh direct sources without querying Remotive")
    args = parser.parse_args()
    if args.employers_only and not args.run:
        parser.error("--employers-only requires --run")
    try:
        report = rescreen_saved() if args.rescreen_saved else run(employers_only=args.employers_only)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, zipfile.BadZipFile,
            KeyError, ElementTree.ParseError) as exc:
        print(f"Search failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    counts = report["counts"]
    print(f"Saved screening run {report['run_id']}: {counts['shortlist']} shortlisted, "
          f"{counts['needs_review']} need verification, {counts['excluded']} screened out.")
    print("Coverage is incomplete. No applications were submitted.")
    return 2 if args.run and report.get("discovery", {}).get("execution", {}).get("partial") else 0


if __name__ == "__main__":
    sys.exit(main())
