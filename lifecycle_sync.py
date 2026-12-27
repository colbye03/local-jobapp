"""Keep the application lifecycle in step with the saved search report, the confirmed-application ledger
and the résumé engine. Only the user can record an application; nothing here applies to a job."""

from pathlib import Path
from contextlib import closing
import hashlib
import sqlite3
import sys

import applied_jobs
import application_lifecycle as lifecycle
import northstar_db

ROOT = Path(__file__).resolve().parent
LEDGER_LABEL = "applied-jobs.json"
REVIEW_LABEL = "job-reviews.json (your 'I already applied' confirmations)"
# The system may advance a requisition only through these early stages; everything later is the user's call.
SYSTEM_STAGES = ("Discovered", "Evaluated", "Shortlisted", "Résumé generated")


def target_stage(job, watched=False):
    fit = job.get("fit") or {}
    if watched or fit.get("recommendation") == "APPLY":
        return "Shortlisted"
    if fit or job.get("validation"):
        return "Evaluated"
    return "Discovered"


def advance(db, key, current, target, reason, source="search"):
    """Move forward through SYSTEM_STAGES only; returns the resulting status."""
    if current not in SYSTEM_STAGES or target not in SYSTEM_STAGES:
        return current
    for step in SYSTEM_STAGES[SYSTEM_STAGES.index(current) + 1:SYSTEM_STAGES.index(target) + 1]:
        lifecycle.set_status(db, key, step, actor="system", source=source, reason=reason)
        current = step
    return current


def confirmed_entries(ledger, reviews):
    """(ledger entries, review-confirmed keys), both of which the user has explicitly confirmed."""
    entries = [item for item in (ledger or {}).get("confirmed", []) if isinstance(item, dict)]
    review_keys = [key for key, review in (reviews or {}).items()
                   if applied_jobs.review_confirms_application(review)]
    return entries, review_keys


def sync_report(report, ledger=None, reviews=None, watchlist=None, db=None):
    """Track every report job, import confirmed applications, and advance the early stages."""
    watchlist = watchlist or {}
    summary = {"tracked": 0, "advanced": 0, "skipped": 0, "imported": 0}
    entries, review_keys = confirmed_entries(ledger, reviews)
    if entries:
        summary["imported"] += len(lifecycle.import_confirmed(db, entries, LEDGER_LABEL)["imported"])
    if review_keys:
        summary["imported"] += len(lifecycle.import_confirmed(db, review_keys, REVIEW_LABEL)["imported"])
    for job in report.get("jobs", []):
        key = job.get("job_key")
        if not key:
            summary["skipped"] += 1
            continue
        try:
            state = lifecycle.track_job(db, job, actor="system", source="search")
            summary["tracked"] += 1
            before = state["status"]
            after = advance(db, key, before, target_stage(job, key in watchlist),
                            "Advanced automatically from the latest evidence screening.")
            summary["advanced"] += before != after
        except lifecycle.LifecycleError as exc:
            summary["skipped"] += 1
            print(f"Lifecycle skipped one job: {exc}", file=sys.stderr)
    return summary


def guarded_sync(report, ledger=None, reviews=None, watchlist=None, db=None):
    """Lifecycle bookkeeping must never stop a job search."""
    try:
        return sync_report(report, ledger, reviews, watchlist, db)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(f"Lifecycle sync failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return {"error": type(exc).__name__}


def ensure_tracked(job, db=None):
    """The application record for a report job, creating it at 'Discovered' when it is new."""
    return (lifecycle.get_application(db, job["job_key"])
            or lifecycle.track_job(db, job, actor="system", source="search"))


def resume_generated(job, result, db=None):
    """Associate a tailored résumé with the exact requisition and note it in the lifecycle history."""
    state = ensure_tracked(job, db)
    key = job["job_key"]
    docx = Path(result["docx"])
    sha = ""
    try:
        sha = hashlib.sha256(docx.read_bytes()).hexdigest()
    except OSError:
        pass
    lifecycle.attach_resume(db, key, f"v{result['version']}-{result['track']}", docx.name, sha)
    stage = state["status"]
    if stage in SYSTEM_STAGES:
        stage = advance(db, key, stage, "Résumé generated",
                        f"Tailored résumé v{result['version']} generated and awaiting your review.", "resume-engine")
    return stage


def record_applied(job_key, *, reason, occurred_at=None, db=None, confirmed_keys=None):
    """The user's explicit confirmation. A second application to one requisition is never recorded."""
    allowed, why = lifecycle.can_apply(db, job_key, confirmed_keys)
    if not allowed:
        raise lifecycle.TransitionNotAllowed(why)
    state = lifecycle.get_application(db, job_key)
    if state is None:
        raise lifecycle.LifecycleError("Unknown application; open it from a saved posting first.")
    return lifecycle.set_status(db, job_key, "Applied", actor="user", source="dashboard", reason=reason,
                                occurred_at=occurred_at, force="Applied" not in state["allowed_next"])


def database_path(database):
    """The lifecycle database that sits beside a search database."""
    return Path(database).with_name(northstar_db.DATABASE.name)


def applied_keys(database):
    """Read positive application events without creating or migrating the lifecycle database."""
    path = Path(database)
    try:
        path.stat()
    except FileNotFoundError:
        return set()
    states = sorted(lifecycle.APPLIED_STATES)
    placeholders = ",".join("?" for _ in states)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        has_events = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lifecycle_events'").fetchone()
        if not has_events:
            migrated = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE component=?", (lifecycle.COMPONENT,)).fetchone()
            if not migrated:
                return set()
            raise sqlite3.DatabaseError("Lifecycle migration exists but lifecycle events are missing.")
        return {row[0] for row in connection.execute(
            f"SELECT DISTINCT job_key FROM lifecycle_events WHERE to_status IN ({placeholders})", states)}
