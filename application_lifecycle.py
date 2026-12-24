"""Application lifecycle for Northstar: append-only status history, interviews, description
snapshots and structured feedback, stored in the shared private SQLite database.

Every function takes `db`: a path, None (default northstar.sqlite3) or an open sqlite3 connection.
Status changes are append-only events; `lifecycle_status` is a projection written in the same
transaction and can be verified or rebuilt from the events. Nothing here can write résumé or
profile files, and feedback never changes application facts.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
import sqlite3

import northstar_db

COMPONENT = "lifecycle"
STATUSES = (
    "Discovered", "Evaluated", "Shortlisted", "Résumé generated", "Ready to apply", "Applied",
    "Recruiter contacted", "Interview scheduled", "Interview completed", "Rejected",
    "Offer received", "Withdrawn", "Archived",
)
ACTORS = ("user", "system", "agent")
USER_ONLY_STATUSES = frozenset({"Applied", "Withdrawn", "Offer received"})
APPLIED_STATES = frozenset({
    "Applied", "Recruiter contacted", "Interview scheduled", "Interview completed", "Rejected",
    "Offer received",
})
TRANSITIONS = {
    "Discovered": frozenset({"Evaluated", "Archived"}),
    "Evaluated": frozenset({"Shortlisted", "Archived"}),
    "Shortlisted": frozenset({"Résumé generated", "Withdrawn", "Archived"}),
    "Résumé generated": frozenset({"Ready to apply", "Withdrawn", "Archived"}),
    "Ready to apply": frozenset({"Applied", "Withdrawn", "Archived"}),
    "Applied": frozenset({"Recruiter contacted", "Interview scheduled", "Rejected", "Withdrawn", "Archived"}),
    "Recruiter contacted": frozenset({"Interview scheduled", "Rejected", "Withdrawn", "Archived"}),
    "Interview scheduled": frozenset({"Interview completed", "Rejected", "Withdrawn", "Archived"}),
    "Interview completed": frozenset({
        "Interview scheduled", "Offer received", "Rejected", "Withdrawn", "Archived"}),
    "Offer received": frozenset({"Withdrawn", "Archived"}),
    "Rejected": frozenset({"Archived"}),
    "Withdrawn": frozenset({"Archived"}),
    "Archived": frozenset(),
}
FEEDBACK_LABELS = (
    "recommendation_accurate", "recommendation_inaccurate", "too_coding_intensive",
    "compensation_too_low", "misclassified", "not_senior_enough", "previously_applied",
    "resume_accurate", "resume_insufficient", "interview_obtained", "offer_obtained",
)
INTERVIEW_KINDS = (
    "recruiter_screen", "hiring_manager", "technical", "behavioral", "panel", "onsite", "final", "other",
)
PAY_STATUSES = frozenset({"meets", "overlaps", "below", "unverified"})
LIMITS = {
    "job_key": 300, "employer": 200, "job_title": 300, "requisition_id": 100, "posting_url": 2000,
    "location": 300, "source": 120, "compensation": 300, "notes": 2000, "outcome": 300, "reason": 500,
    "recruiter_name": 120, "recruiter_email": 254, "recruiter_notes": 1000, "interview_note": 600,
    "feedback_note": 600, "ledger_source": 200, "resume_version_id": 120, "resume_file": 300,
    "resume_sha256": 64, "description": 100_000, "applied_on": 10,
}
MULTILINE = frozenset({"notes", "reason", "recruiter_notes", "interview_note", "feedback_note", "description"})
EDITABLE = (
    "employer", "job_title", "requisition_id", "posting_url", "location", "source", "compensation",
    "notes", "outcome", "applied_on", "recruiter_name", "recruiter_email", "recruiter_notes",
    "resume_version_id", "resume_file", "resume_sha256", "fit_total", "fit_recommendation",
)

SCHEMA_V1 = """
CREATE TABLE lifecycle_applications(
    job_key TEXT PRIMARY KEY CHECK(length(job_key) BETWEEN 1 AND 300),
    employer TEXT NOT NULL DEFAULT '',
    job_title TEXT NOT NULL DEFAULT '',
    requisition_id TEXT NOT NULL DEFAULT '',
    posting_url TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    compensation TEXT NOT NULL DEFAULT '',
    pay_low INTEGER,
    pay_high INTEGER,
    pay_status TEXT NOT NULL DEFAULT '',
    fit_total REAL,
    fit_recommendation TEXT NOT NULL DEFAULT '',
    role_families TEXT NOT NULL DEFAULT '[]',
    keywords TEXT NOT NULL DEFAULT '[]',
    resume_version_id TEXT NOT NULL DEFAULT '',
    resume_file TEXT NOT NULL DEFAULT '',
    resume_sha256 TEXT NOT NULL DEFAULT '',
    applied_resume_version_id TEXT NOT NULL DEFAULT '',
    applied_on TEXT NOT NULL DEFAULT '',
    recruiter_name TEXT NOT NULL DEFAULT '',
    recruiter_email TEXT NOT NULL DEFAULT '',
    recruiter_notes TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE lifecycle_events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_key TEXT NOT NULL REFERENCES lifecycle_applications(job_key),
    from_status TEXT CHECK(from_status IS NULL OR from_status IN (
        'Discovered','Evaluated','Shortlisted','Résumé generated','Ready to apply','Applied',
        'Recruiter contacted','Interview scheduled','Interview completed','Rejected',
        'Offer received','Withdrawn','Archived')),
    to_status TEXT NOT NULL CHECK(to_status IN (
        'Discovered','Evaluated','Shortlisted','Résumé generated','Ready to apply','Applied',
        'Recruiter contacted','Interview scheduled','Interview completed','Rejected',
        'Offer received','Withdrawn','Archived')),
    kind TEXT NOT NULL CHECK(kind IN ('transition','forced','ledger_import')),
    actor TEXT NOT NULL CHECK(actor IN ('user','system','agent')),
    source TEXT NOT NULL CHECK(length(source) BETWEEN 1 AND 40),
    reason TEXT NOT NULL DEFAULT '' CHECK(length(reason) <= 500),
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    CHECK(actor = 'user' OR to_status NOT IN ('Applied','Withdrawn','Offer received')
          OR kind = 'ledger_import'),
    CHECK(kind <> 'ledger_import' OR (actor = 'system' AND source = 'ledger' AND to_status = 'Applied')),
    CHECK(source <> 'ledger' OR kind = 'ledger_import'),
    CHECK(kind <> 'forced' OR (actor = 'user' AND length(reason) > 0))
);
CREATE INDEX lifecycle_events_key ON lifecycle_events(job_key, id);
CREATE TABLE lifecycle_status(
    job_key TEXT PRIMARY KEY REFERENCES lifecycle_applications(job_key),
    status TEXT NOT NULL CHECK(status IN (
        'Discovered','Evaluated','Shortlisted','Résumé generated','Ready to apply','Applied',
        'Recruiter contacted','Interview scheduled','Interview completed','Rejected',
        'Offer received','Withdrawn','Archived')),
    since TEXT NOT NULL,
    last_event_id INTEGER NOT NULL,
    event_count INTEGER NOT NULL
);
CREATE INDEX lifecycle_status_status ON lifecycle_status(status);
CREATE TABLE lifecycle_interviews(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_key TEXT NOT NULL REFERENCES lifecycle_applications(job_key),
    scheduled_for TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN (
        'recruiter_screen','hiring_manager','technical','behavioral','panel','onsite','final','other')),
    note TEXT NOT NULL DEFAULT '' CHECK(length(note) <= 600),
    created_at TEXT NOT NULL,
    cancelled_at TEXT
);
CREATE TABLE lifecycle_snapshots(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_key TEXT NOT NULL REFERENCES lifecycle_applications(job_key),
    sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
    body TEXT NOT NULL,
    truncated INTEGER NOT NULL DEFAULT 0,
    captured_at TEXT NOT NULL
);
CREATE INDEX lifecycle_snapshots_key ON lifecycle_snapshots(job_key, id);
CREATE TABLE lifecycle_feedback(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_key TEXT NOT NULL CHECK(length(job_key) BETWEEN 1 AND 300),
    label TEXT NOT NULL CHECK(label IN (
        'recommendation_accurate','recommendation_inaccurate','too_coding_intensive',
        'compensation_too_low','misclassified','not_senior_enough','previously_applied',
        'resume_accurate','resume_insufficient','interview_obtained','offer_obtained')),
    note TEXT NOT NULL DEFAULT '' CHECK(length(note) <= 600),
    fit_total REAL,
    fit_recommendation TEXT NOT NULL DEFAULT '',
    resume_version_id TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL CHECK(actor IN ('user','system','agent')),
    source TEXT NOT NULL CHECK(length(source) BETWEEN 1 AND 40),
    recorded_at TEXT NOT NULL
);
CREATE INDEX lifecycle_feedback_key ON lifecycle_feedback(job_key, id);
CREATE TRIGGER lifecycle_events_no_update BEFORE UPDATE ON lifecycle_events
BEGIN SELECT RAISE(ABORT, 'lifecycle_events is append-only'); END;
CREATE TRIGGER lifecycle_events_no_delete BEFORE DELETE ON lifecycle_events
BEGIN SELECT RAISE(ABORT, 'lifecycle_events is append-only'); END;
CREATE TRIGGER lifecycle_events_no_replace BEFORE INSERT ON lifecycle_events
WHEN EXISTS(SELECT 1 FROM lifecycle_events WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'lifecycle_events is append-only'); END;
CREATE TRIGGER lifecycle_snapshots_no_update BEFORE UPDATE ON lifecycle_snapshots
BEGIN SELECT RAISE(ABORT, 'lifecycle_snapshots is append-only'); END;
CREATE TRIGGER lifecycle_snapshots_no_delete BEFORE DELETE ON lifecycle_snapshots
BEGIN SELECT RAISE(ABORT, 'lifecycle_snapshots is append-only'); END;
CREATE TRIGGER lifecycle_snapshots_no_replace BEFORE INSERT ON lifecycle_snapshots
WHEN EXISTS(SELECT 1 FROM lifecycle_snapshots WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'lifecycle_snapshots is append-only'); END;
CREATE TRIGGER lifecycle_feedback_no_update BEFORE UPDATE ON lifecycle_feedback
BEGIN SELECT RAISE(ABORT, 'lifecycle_feedback is append-only'); END;
CREATE TRIGGER lifecycle_feedback_no_delete BEFORE DELETE ON lifecycle_feedback
BEGIN SELECT RAISE(ABORT, 'lifecycle_feedback is append-only'); END;
CREATE TRIGGER lifecycle_feedback_no_replace BEFORE INSERT ON lifecycle_feedback
WHEN EXISTS(SELECT 1 FROM lifecycle_feedback WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'lifecycle_feedback is append-only'); END;
"""
MIGRATIONS = [SCHEMA_V1]

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,39}")
_PATTERNS = {
    "posting_url": re.compile(r"https?://[^\s<>\"']+"),
    "recruiter_email": re.compile(r"[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,24}"),
    "resume_sha256": re.compile(r"[0-9a-f]{64}"),
}
_PLACEHOLDERS = ",".join("?" * len(APPLIED_STATES))


class LifecycleError(ValueError):
    """Invalid input or a lifecycle rule violation."""


class TransitionNotAllowed(LifecycleError):
    """The requested status change is not in the transition table."""


class ActorNotAllowed(LifecycleError):
    """The actor may not perform this action."""


def now():
    return northstar_db.now()


def connect(path=None):
    """Open (and migrate) the Northstar database for lifecycle use."""
    connection = northstar_db.connect(path)
    northstar_db.migrate(connection, COMPONENT, MIGRATIONS)
    return connection


@contextmanager
def session(db=None):
    """Yield a migrated connection for a path/None, or reuse (and leave open) a given connection."""
    owned = not isinstance(db, sqlite3.Connection)
    connection = northstar_db.connect(db) if owned else db
    try:
        northstar_db.migrate(connection, COMPONENT, MIGRATIONS)
        yield connection
    finally:
        if owned:
            connection.close()


@contextmanager
def _tx(connection):
    """Atomic write block; nests as a savepoint inside a caller's transaction."""
    nested = connection.in_transaction
    connection.execute("SAVEPOINT lifecycle" if nested else "BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if nested:
            connection.execute("ROLLBACK TO lifecycle")
            connection.execute("RELEASE lifecycle")
        else:
            connection.rollback()
        raise
    if nested:
        connection.execute("RELEASE lifecycle")
    else:
        connection.commit()


def _all(connection, sql, params=()):
    cursor = connection.execute(sql, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _one(connection, sql, params=()):
    rows = _all(connection, sql, params)
    return rows[0] if rows else None


def _text(field, value, clip=False):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise LifecycleError(f"{field} must be text.")
    value = _CONTROL.sub("", value)
    value = value.replace("\r\n", "\n").strip() if field in MULTILINE else " ".join(value.split())
    limit = LIMITS[field]
    if len(value) > limit:
        if not clip:
            raise LifecycleError(f"{field} is limited to {limit} characters.")
        value = value[:limit]
    return value


def _when(field, value):
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(value.strip())
    except (ValueError, AttributeError):
        raise LifecycleError(f"{field} must be an ISO 8601 date or time.") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _event_time(occurred_at, stamp):
    """Real-world event time: defaults to the recording time and may not be in the future."""
    if occurred_at in (None, ""):
        return stamp
    when = _when("occurred_at", occurred_at)
    if datetime.fromisoformat(when) > datetime.fromisoformat(stamp) + timedelta(days=1):
        raise LifecycleError("occurred_at cannot be in the future.")
    return when


def _value(field, value, clip=False):
    """Validate one editable field. clip=True is the lenient path for scraped report data."""
    if field == "applied_on":
        return _when(field, value)[:10] if value not in (None, "") else ""
    pattern = _PATTERNS.get(field)
    try:
        text = _text(field, value, clip=clip and not pattern)
        if text and pattern and not pattern.fullmatch(text.lower() if field == "resume_sha256" else text):
            raise LifecycleError(f"{field} is not valid.")
    except LifecycleError:
        if clip:
            return ""
        raise
    return text.lower() if field == "resume_sha256" else text


def _number(value, strict=False):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) \
            and abs(value) <= 1_000_000:
        return float(value)
    if strict:
        raise LifecycleError("Fit total must be a finite number.")
    return None


def recommendation_label(value):
    """Normalise a recommendation given as a string or a dict ({'recommendation'|'label'|'decision': ...})."""
    if isinstance(value, dict):
        value = value.get("recommendation") or value.get("label") or value.get("decision")
    if not isinstance(value, str):
        return ""
    value = " ".join(_CONTROL.sub("", value).split()).upper()
    return value if len(value) <= 24 else ""


def job_fit(job):
    """(total, recommendation) from a report job: job['fit'] = {total, recommendation, ...}; both optional."""
    fit = job.get("fit") if isinstance(job.get("fit"), dict) else {}
    recommendation = recommendation_label(fit.get("recommendation") or job.get("recommendation"))
    return _number(fit.get("total")), recommendation


def _key(value):
    if not isinstance(value, str):
        raise LifecycleError("job_key must be text.")
    value = value.strip()
    if (not value or len(value) > LIMITS["job_key"] or _CONTROL.search(value)
            or any(character.isspace() for character in value)):
        raise LifecycleError("Invalid job_key.")
    return value


def _actor(actor):
    if actor not in ACTORS:
        raise LifecycleError("actor must be 'user', 'system' or 'agent'.")
    return actor


def _source(source):
    if not isinstance(source, str) or not _TOKEN.fullmatch(source.strip().lower()):
        raise LifecycleError("source must be a short token such as 'dashboard'.")
    return source.strip().lower()


def allowed_transitions(status):
    """Statuses reachable from `status` without force (user-only ones still need actor 'user')."""
    return sorted(TRANSITIONS.get(status, ()), key=STATUSES.index)


def _current(connection, key):
    row = connection.execute("SELECT status FROM lifecycle_status WHERE job_key=?", (key,)).fetchone()
    return row[0] if row else None


def _first_applied(connection, key):
    return _one(
        connection,
        f"SELECT kind, actor, source, occurred_at FROM lifecycle_events WHERE job_key=? "
        f"AND to_status IN ({_PLACEHOLDERS}) ORDER BY id LIMIT 1",
        (key, *sorted(APPLIED_STATES)),
    )


def _append_event(connection, key, from_status, to_status, *, kind, actor, source, reason, occurred_at, stamp):
    """Insert one event and update the status projection; callers hold the transaction."""
    event_id = connection.execute(
        "INSERT INTO lifecycle_events(job_key, from_status, to_status, kind, actor, source, reason, "
        "occurred_at, recorded_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (key, from_status, to_status, kind, actor, source, reason, occurred_at, stamp),
    ).lastrowid
    connection.execute(
        "INSERT INTO lifecycle_status(job_key, status, since, last_event_id, event_count) VALUES(?,?,?,?,1) "
        "ON CONFLICT(job_key) DO UPDATE SET status=excluded.status, since=excluded.since, "
        "last_event_id=excluded.last_event_id, event_count=lifecycle_status.event_count + 1",
        (key, to_status, occurred_at, event_id),
    )
    if to_status == "Applied":
        connection.execute(
            "UPDATE lifecycle_applications SET applied_resume_version_id=resume_version_id, "
            "applied_on=CASE WHEN applied_on='' THEN ? ELSE applied_on END, updated_at=? WHERE job_key=?",
            (occurred_at[:10], stamp, key),
        )
    return event_id


def _json_list(values, count, size):
    if not isinstance(values, (list, tuple)):
        return "[]"
    clean = []
    for item in values:
        if isinstance(item, str) and (item := " ".join(_CONTROL.sub("", item).split())[:size]) \
                and item not in clean:
            clean.append(item)
    return json.dumps(clean[:count], ensure_ascii=False)


def _money(value):
    number = _number(value)
    return int(number) if number is not None and 0 <= number <= 10_000_000 else None


def _job_fields(job):
    validation = job.get("validation") if isinstance(job.get("validation"), dict) else {}
    pay = validation.get("pay") if isinstance(validation.get("pay"), dict) else {}
    low, high = _money(pay.get("low")), _money(pay.get("high"))
    total, recommendation = job_fit(job)
    requisition = job.get("requisition_id")
    return {
        "employer": _value("employer", job.get("company"), True),
        "job_title": _value("job_title", job.get("title"), True),
        "requisition_id": _value("requisition_id", str(requisition) if isinstance(requisition, int)
                                 and not isinstance(requisition, bool) else requisition, True),
        "posting_url": _value("posting_url", job.get("url"), True),
        "location": _value("location", job.get("location"), True),
        "source": _value("source", job.get("source"), True),
        "compensation": (f"${low:,}–${high:,} annual base" if low is not None and high is not None
                         else _value("compensation", job.get("salary_status"), True)),
        "pay_low": low, "pay_high": high,
        "pay_status": pay.get("status") if pay.get("status") in PAY_STATUSES else "",
        "fit_total": total, "fit_recommendation": recommendation,
        "role_families": _json_list(job.get("job_families"), 20, 60),
        "keywords": _json_list(job.get("recognized_keywords"), 60, 60),
    }


def _snapshot(connection, key, text, stamp):
    try:
        body, truncated = _text("description", text), 0
    except LifecycleError:
        body, truncated = _text("description", text, clip=True), 1
    if not body:
        return {"created": False, "sha256": ""}
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    latest = connection.execute(
        "SELECT sha256 FROM lifecycle_snapshots WHERE job_key=? ORDER BY id DESC LIMIT 1", (key,)
    ).fetchone()
    if latest and latest[0] == digest:
        return {"created": False, "sha256": digest}
    connection.execute(
        "INSERT INTO lifecycle_snapshots(job_key, sha256, body, truncated, captured_at) VALUES(?,?,?,?,?)",
        (key, digest, body, truncated, stamp),
    )
    return {"created": True, "sha256": digest}


def track_job(db, job, *, actor="system", source="search", at=None):
    """Create an application at 'Discovered' (or refresh report-derived fields) from a search-report job.

    Reads job_key/url, company, title, requisition_id, location, source, description, fit, validation.pay,
    job_families, recognized_keywords. Notes, outcome, recruiter, résumé and application date are never
    touched here, and the fit frozen at application time is kept once the job has been applied to.
    """
    if not isinstance(job, dict):
        raise LifecycleError("job must be a dict.")
    key = _key(job.get("job_key") or job.get("url"))
    actor, source = _actor(actor), _source(source)
    if source == "ledger":
        raise ActorNotAllowed("The 'ledger' source is reserved for import_confirmed().")
    fields = _job_fields(job)
    with session(db) as connection, _tx(connection):
        stamp = now()
        when = _event_time(at, stamp)
        existing = connection.execute(
            "SELECT fit_total FROM lifecycle_applications WHERE job_key=?", (key,)).fetchone()
        if existing:
            frozen = existing[0] is not None and _first_applied(connection, key) is not None
            changes = {name: value for name, value in fields.items()
                       if value not in ("", None, "[]") and not (frozen and name.startswith("fit_"))}
            if changes:
                connection.execute(
                    f"UPDATE lifecycle_applications SET {', '.join(f'{name}=?' for name in changes)}, "
                    "updated_at=? WHERE job_key=?", (*changes.values(), stamp, key))
        else:
            names = ", ".join(("job_key", *fields, "created_at", "updated_at"))
            connection.execute(
                f"INSERT INTO lifecycle_applications({names}) VALUES({','.join('?' * (len(fields) + 3))})",
                (key, *fields.values(), stamp, stamp))
            _append_event(connection, key, None, "Discovered", kind="transition", actor=actor, source=source,
                          reason="Tracked from the search report.", occurred_at=when, stamp=stamp)
        if isinstance(job.get("description"), str):
            _snapshot(connection, key, job["description"], stamp)
        return _describe(connection, key)


def set_status(db, job_key, status, *, actor, source="dashboard", reason="", occurred_at=None, force=False):
    """Append a status-change event after enforcing actor and transition rules; returns the new state.

    'Applied', 'Withdrawn' and 'Offer received' need actor 'user'. A step outside TRANSITIONS needs
    force=True, actor 'user' and a non-empty reason (recorded as a 'forced' event). A second 'Applied' for
    the same requisition is never allowed. `occurred_at` records when it really happened (not in the future).
    """
    key = _key(job_key)
    if status not in STATUSES:
        raise LifecycleError(f"Unknown status: {str(status)[:60]!r}.")
    actor, source, reason = _actor(actor), _source(source), _text("reason", reason)
    if source == "ledger":
        raise ActorNotAllowed("The 'ledger' source is reserved for import_confirmed().")
    if status in USER_ONLY_STATUSES and actor != "user":
        raise ActorNotAllowed(f"Only an explicit user action can set {status!r}.")
    if force and actor != "user":
        raise ActorNotAllowed("Only the user can force a transition.")
    if force and not reason:
        raise LifecycleError("A forced transition requires a reason.")
    with session(db) as connection, _tx(connection):
        current = _current(connection, key)
        if current is None:
            raise LifecycleError("Unknown application; track it first.")
        if status == current:
            raise TransitionNotAllowed(f"Already {current!r}.")
        allowed = status in TRANSITIONS[current]
        if not allowed and not force:
            options = ", ".join(allowed_transitions(current)) or "none (use force with a reason)"
            raise TransitionNotAllowed(f"{current} -> {status} is not a valid transition; allowed: {options}.")
        if status == "Applied" and _first_applied(connection, key):
            raise TransitionNotAllowed("This requisition already has a confirmed application; "
                                       "applying again is not allowed.")
        stamp = now()
        when = _event_time(occurred_at, stamp)
        event_id = _append_event(
            connection, key, current, status, kind="transition" if allowed else "forced", actor=actor,
            source=source, reason=reason, occurred_at=when, stamp=stamp)
    return {"job_key": key, "from_status": current, "status": status, "event_id": event_id,
            "kind": "transition" if allowed else "forced", "occurred_at": when}


def update_application(db, job_key, **fields):
    """Edit application facts (see EDITABLE). Over-long or malformed values are rejected, never truncated."""
    key = _key(job_key)
    unknown = sorted(set(fields) - set(EDITABLE))
    if unknown or not fields:
        raise LifecycleError(f"Unknown or read-only field(s): {unknown}" if unknown else "Nothing to update.")
    values = {}
    for name, value in fields.items():
        if name == "fit_total":
            values[name] = None if value is None else _number(value, strict=True)
        elif name == "fit_recommendation":
            values[name] = recommendation_label(value) if value else ""
            if value and not values[name]:
                raise LifecycleError("fit_recommendation is not valid.")
        else:
            values[name] = _value(name, value)
    with session(db) as connection, _tx(connection):
        cursor = connection.execute(
            f"UPDATE lifecycle_applications SET {', '.join(f'{name}=?' for name in values)}, updated_at=? "
            "WHERE job_key=?", (*values.values(), now(), key))
        if not cursor.rowcount:
            raise LifecycleError("Unknown application; track it first.")
        return _describe(connection, key)


def attach_resume(db, job_key, version_id, file="", sha256=""):
    """Record the tailored résumé version used for this requisition. Never changes the status."""
    if not _text("resume_version_id", version_id):
        raise LifecycleError("version_id is required.")
    return update_application(db, job_key, resume_version_id=version_id, resume_file=file, resume_sha256=sha256)


def snapshot_description(db, job_key, text):
    """Store a job-description snapshot only when its content (sha256) differs from the latest one."""
    key = _key(job_key)
    with session(db) as connection, _tx(connection):
        if not connection.execute("SELECT 1 FROM lifecycle_applications WHERE job_key=?", (key,)).fetchone():
            raise LifecycleError("Unknown application; track it first.")
        return _snapshot(connection, key, text, now())


def description_history(db, job_key):
    """Snapshot metadata (oldest first); use description_text() for a body."""
    with session(db) as connection:
        return _all(connection, "SELECT id, sha256, length(body) AS length, truncated, captured_at "
                                "FROM lifecycle_snapshots WHERE job_key=? ORDER BY id", (_key(job_key),))


def description_text(db, job_key, sha256=None):
    """Body of the latest snapshot, or of the newest snapshot with this sha256; None if absent."""
    with session(db) as connection:
        row = _one(connection, "SELECT body FROM lifecycle_snapshots WHERE job_key=? "
                               "AND (? IS NULL OR sha256=?) ORDER BY id DESC LIMIT 1",
                   (_key(job_key), sha256, sha256))
    return row["body"] if row else None


def add_interview(db, job_key, scheduled_for, kind="other", note=""):
    """Record one interview date (multiple allowed). Does not change the status."""
    key = _key(job_key)
    if kind not in INTERVIEW_KINDS:
        raise LifecycleError(f"kind must be one of {', '.join(INTERVIEW_KINDS)}.")
    when, note = _when("scheduled_for", scheduled_for), _text("interview_note", note)
    with session(db) as connection, _tx(connection):
        if not connection.execute("SELECT 1 FROM lifecycle_applications WHERE job_key=?", (key,)).fetchone():
            raise LifecycleError("Unknown application; track it first.")
        interview_id = connection.execute(
            "INSERT INTO lifecycle_interviews(job_key, scheduled_for, kind, note, created_at) VALUES(?,?,?,?,?)",
            (key, when, kind, note, now())).lastrowid
    return {"id": interview_id, "job_key": key, "scheduled_for": when, "kind": kind, "note": note}


def cancel_interview(db, interview_id):
    """Mark an interview as cancelled (kept for the record); returns False if unknown."""
    with session(db) as connection, _tx(connection):
        return bool(connection.execute(
            "UPDATE lifecycle_interviews SET cancelled_at=? WHERE id=? AND cancelled_at IS NULL",
            (now(), interview_id)).rowcount)


def add_feedback(db, job_key, label, note="", *, fit=None, resume_version_id=None, actor="user",
                 source="dashboard"):
    """Append structured feedback. Fit and résumé version default to the application's current values."""
    key = _key(job_key)
    if label not in FEEDBACK_LABELS:
        raise LifecycleError(f"label must be one of {', '.join(FEEDBACK_LABELS)}.")
    actor, source, note = _actor(actor), _source(source), _text("feedback_note", note)
    if fit is not None and not isinstance(fit, dict):
        raise LifecycleError("fit must be a dict such as {'total': 82, 'recommendation': 'APPLY'}.")
    total, recommendation = job_fit({"fit": fit}) if fit else (None, "")
    resume = _text("resume_version_id", resume_version_id)
    with session(db) as connection, _tx(connection):
        app = _one(connection, "SELECT fit_total, fit_recommendation, applied_resume_version_id, "
                               "resume_version_id FROM lifecycle_applications WHERE job_key=?", (key,))
        if app:
            if not fit:
                total, recommendation = app["fit_total"], app["fit_recommendation"]
            resume = resume or app["applied_resume_version_id"] or app["resume_version_id"]
        feedback_id = connection.execute(
            "INSERT INTO lifecycle_feedback(job_key, label, note, fit_total, fit_recommendation, "
            "resume_version_id, actor, source, recorded_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (key, label, note, total, recommendation, resume, actor, source, now())).lastrowid
    return {"id": feedback_id, "job_key": key, "label": label, "note": note, "fit_total": total,
            "fit_recommendation": recommendation, "resume_version_id": resume}


def feedback_history(db, job_key=None, limit=200):
    """Feedback rows, newest first; optionally for one job_key."""
    limit = max(1, min(int(limit), 1000))
    key = None if job_key is None else _key(job_key)
    with session(db) as connection:
        return _all(connection, "SELECT * FROM lifecycle_feedback WHERE (? IS NULL OR job_key=?) "
                                "ORDER BY id DESC LIMIT ?", (key, key, limit))


def _describe(connection, key):
    app = _one(connection, "SELECT a.*, s.status, s.since AS status_since, s.last_event_id, s.event_count "
                           "FROM lifecycle_applications a LEFT JOIN lifecycle_status s USING(job_key) "
                           "WHERE a.job_key=?", (key,))
    if not app:
        return None
    app["role_families"] = json.loads(app["role_families"])
    app["keywords"] = json.loads(app["keywords"])
    app["allowed_next"] = allowed_transitions(app["status"])
    app["interviews"] = _all(connection, "SELECT id, scheduled_for, kind, note, cancelled_at "
                                         "FROM lifecycle_interviews WHERE job_key=? ORDER BY scheduled_for, id",
                             (key,))
    snapshots = _one(connection, "SELECT COUNT(*) AS count, MAX(id) AS latest FROM lifecycle_snapshots "
                                 "WHERE job_key=?", (key,))
    latest = connection.execute("SELECT sha256 FROM lifecycle_snapshots WHERE id=?",
                                (snapshots["latest"],)).fetchone() if snapshots["latest"] else None
    app["description_snapshots"] = snapshots["count"]
    app["description_sha256"] = latest[0] if latest else ""
    applied = _first_applied(connection, key)
    app["confirmed_applied"] = bool(applied)
    return app


def get_application(db, job_key):
    """Full application record (facts, status, allowed_next, interviews, snapshot summary) or None."""
    with session(db) as connection:
        return _describe(connection, _key(job_key))


def list_applications(db, status=None, limit=500):
    """Compact rows for a list view, most recently changed first; optionally one status."""
    if status is not None and status not in STATUSES:
        raise LifecycleError("Unknown status filter.")
    limit = max(1, min(int(limit), 1000))
    with session(db) as connection:
        return _all(
            connection,
            "SELECT a.job_key, a.employer, a.job_title, a.location, a.fit_total, a.fit_recommendation, "
            "a.applied_on, s.status, s.since FROM lifecycle_applications a JOIN lifecycle_status s "
            "USING(job_key) WHERE (? IS NULL OR s.status=?) ORDER BY s.since DESC, a.job_key LIMIT ?",
            (status, status, limit))


def history(db, job_key):
    """The auditable event history for one requisition, oldest first."""
    with session(db) as connection:
        return _all(connection, "SELECT id, from_status, to_status, kind, actor, source, reason, "
                                "occurred_at, recorded_at FROM lifecycle_events WHERE job_key=? ORDER BY id",
                    (_key(job_key),))


def can_apply(db, job_key, confirmed_keys=None):
    """(allowed, reason). False for any requisition with a confirmed application, never re-apply.

    `confirmed_keys` optionally cross-checks applied_jobs.recorded_keys(ledger) even before it is imported.
    """
    try:
        key = _key(job_key)
    except LifecycleError:
        return False, "Invalid requisition key; application history cannot be verified."
    if confirmed_keys is not None and key in set(confirmed_keys):
        return False, "This requisition is confirmed as applied in your application ledger. Do not re-apply."
    with session(db) as connection:
        applied = _first_applied(connection, key)
    if applied:
        how = ("imported from your confirmed ledger" if applied["kind"] == "ledger_import"
               else f"recorded by {applied['actor']} via {applied['source']}")
        return False, f"Already applied ({how}, {applied['occurred_at'][:10]}). Do not re-apply."
    return True, "No confirmed application on record for this requisition."


def import_confirmed(db, keys, ledger_source):
    """Seed audited 'Applied' events from the user's confirmed ledger (the only non-user Applied path).

    `keys` is an iterable of requisition keys (applied_jobs.recorded_keys(ledger)) or of ledger entries
    ({'job_key', optional 'company', 'title'}). Idempotent: requisitions with an Applied event are skipped.
    """
    label = _text("ledger_source", ledger_source)
    if not label:
        raise LifecycleError("ledger_source is required.")
    if isinstance(keys, (str, bytes, dict)):
        raise LifecycleError("keys must be an iterable of requisition keys or ledger entries.")
    result = {"imported": [], "already_recorded": [], "invalid": []}
    reason = f"Imported from the user's confirmed application ledger ({label}); not set by this app."
    with session(db) as connection, _tx(connection):
        stamp = now()
        for item in keys:
            entry = item if isinstance(item, dict) else {"job_key": item}
            try:
                key = _key(entry.get("job_key"))
            except LifecycleError:
                result["invalid"].append(str(entry.get("job_key"))[:80])
                continue
            if _first_applied(connection, key):
                result["already_recorded"].append(key)
                continue
            if not connection.execute("SELECT 1 FROM lifecycle_applications WHERE job_key=?", (key,)).fetchone():
                connection.execute(
                    "INSERT INTO lifecycle_applications(job_key, employer, job_title, created_at, updated_at) "
                    "VALUES(?,?,?,?,?)", (key, _value("employer", entry.get("company"), True),
                                          _value("job_title", entry.get("title"), True), stamp, stamp))
            _append_event(connection, key, _current(connection, key), "Applied", kind="ledger_import",
                          actor="system", source="ledger", reason=reason, occurred_at=stamp, stamp=stamp)
            result["imported"].append(key)
    return result


def replay_events(db):
    """Derive the current-state projection purely from the event log."""
    state = {}
    with session(db) as connection:
        for event_id, key, to_status, occurred_at in connection.execute(
                "SELECT id, job_key, to_status, occurred_at FROM lifecycle_events ORDER BY id"):
            count = state[key]["event_count"] + 1 if key in state else 1
            state[key] = {"status": to_status, "since": occurred_at, "last_event_id": event_id,
                          "event_count": count}
    return state


def verify_projection(db):
    """Compare lifecycle_status with a replay of the events and check each event follows the previous one."""
    expected = replay_events(db)
    problems = []
    with session(db) as connection:
        actual = {row["job_key"]: {name: row[name] for name in ("status", "since", "last_event_id", "event_count")}
                  for row in _all(connection, "SELECT * FROM lifecycle_status")}
        previous = {}
        for event_id, key, from_status, to_status in connection.execute(
                "SELECT id, job_key, from_status, to_status FROM lifecycle_events ORDER BY id"):
            if from_status != previous.get(key):
                problems.append(f"event {event_id}: from_status does not follow the previous event")
            previous[key] = to_status
    for key in sorted(set(expected) | set(actual)):
        if expected.get(key) != actual.get(key):
            problems.append(f"projection mismatch for {key}")
    return {"ok": not problems, "applications": len(expected), "problems": problems[:50]}


def rebuild_projection(db):
    """Recreate lifecycle_status from the events (events are never modified); returns the row count."""
    expected = replay_events(db)
    with session(db) as connection, _tx(connection):
        connection.execute("DELETE FROM lifecycle_status")
        connection.executemany(
            "INSERT INTO lifecycle_status(job_key, status, since, last_event_id, event_count) VALUES(?,?,?,?,?)",
            [(key, s["status"], s["since"], s["last_event_id"], s["event_count"]) for key, s in expected.items()])
    return len(expected)
