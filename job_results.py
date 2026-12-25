"""Durable search-result visibility, independent of application and discovery history."""

from contextlib import contextmanager
from html.parser import HTMLParser
import json
import re
import secrets
import sqlite3
import unicodedata

import job_identity
import northstar_db

STATES = ("active", "dismissed", "archived", "cleared")
MAX_SELECTION = 500
MAX_REASON = 600
MIGRATIONS = ["""
CREATE TABLE result_jobs(
    result_key TEXT PRIMARY KEY,
    job TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'active'
        CHECK(visibility IN ('active','dismissed','archived','cleared')),
    reason TEXT NOT NULL DEFAULT '',
    dismissal_posting TEXT NOT NULL DEFAULT '{}',
    revision INTEGER NOT NULL DEFAULT 0,
    retained INTEGER NOT NULL DEFAULT 0,
    changed_at TEXT NOT NULL,
    reconsidered TEXT NOT NULL DEFAULT ''
);
CREATE TABLE result_aliases(
    alias TEXT PRIMARY KEY,
    result_key TEXT NOT NULL REFERENCES result_jobs(result_key)
);
CREATE TABLE result_batches(
    token TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    created_at TEXT NOT NULL,
    undone_at TEXT
);
CREATE TABLE result_events(
    id INTEGER PRIMARY KEY,
    result_key TEXT NOT NULL REFERENCES result_jobs(result_key),
    batch_token TEXT REFERENCES result_batches(token),
    action TEXT NOT NULL,
    before_state TEXT NOT NULL,
    after_revision INTEGER NOT NULL,
    reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX result_events_batch ON result_events(batch_token);
CREATE TRIGGER result_events_no_update BEFORE UPDATE ON result_events
BEGIN SELECT RAISE(ABORT, 'result_events is append-only'); END;
CREATE TRIGGER result_events_no_delete BEFORE DELETE ON result_events
BEGIN SELECT RAISE(ABORT, 'result_events is append-only'); END;
"""]


class ResultError(ValueError):
    """Invalid visibility action."""


class ResultConflict(ResultError):
    """A newer action prevents an atomic undo."""


@contextmanager
def session(db=None):
    owned = not isinstance(db, sqlite3.Connection)
    connection = northstar_db.connect(db) if owned else db
    try:
        northstar_db.migrate(connection, "results", MIGRATIONS)
        yield connection
    finally:
        if owned:
            connection.close()


@contextmanager
def transaction(connection):
    nested = connection.in_transaction
    connection.execute("SAVEPOINT results" if nested else "BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if nested:
            connection.execute("ROLLBACK TO results")
            connection.execute("RELEASE results")
        else:
            connection.rollback()
        raise
    else:
        if nested:
            connection.execute("RELEASE results")
        else:
            connection.commit()


class PostingText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.ignored += 1
        elif tag in ("br", "p", "div", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.ignored = max(0, self.ignored - 1)
        elif tag in ("p", "div", "li"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.ignored:
            self.parts.append(data)


def normalized(value):
    parser = PostingText()
    parser.feed(str(value or ""))
    text = unicodedata.normalize("NFKC", "".join(parser.parts)).casefold()
    # Only standalone posting metadata is noise; dates inside requirements remain evidence.
    lines = [line for line in text.splitlines() if not re.fullmatch(
        r"\s*(?:posted|updated|last updated|date posted|posting date)\s*:?\s*"
        r"(?:\d{4}-\d{2}-\d{2}(?:[t ][\d:.+z-]+)?|\d+\s+(?:hours?|days?|weeks?)\s+ago|today|yesterday)\s*",
        line)]
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", " ".join(lines))
    return " ".join(re.findall(r"\w+|[$€£%+#]", text))


def posting(job):
    """Employer evidence only. AI scores, run identifiers, URLs and timestamps are not posting changes."""
    result = {name: normalized(job.get(name)) for name in ("location", "department", "description")}
    for name, code in job_identity.STATES.items():
        result["location"] = re.sub(rf"\b{re.escape(name)}\b", code.casefold(), result["location"])
    result["title"] = job_identity.title_key(job.get("title"))
    result["company"] = job_identity.company_key(job.get("company"))
    result["workplace"] = normalized(job.get("workplace") or job.get("workplace_type"))
    pay = job.get("structured_pay") or {}
    if isinstance(pay, dict):
        result["pay"] = json.dumps({name: normalized(pay.get(name)) for name in
                                   ("min", "max", "low", "high", "currency", "interval", "unit", "basis")},
                                  sort_keys=True)
    else:
        result["pay"] = normalized(pay)
    result["employer"] = job_identity.is_employer_posting(job)
    return result


def material_change(baseline, job):
    if job.get("carried_forward") or job.get("description_truncated"):
        return False
    current = posting(job)
    if not current["employer"]:
        return False
    for name in ("title", "company", "location", "department", "workplace", "pay"):
        if current.get(name) and baseline.get(name) and current[name] != baseline[name]:
            return True
    before, after = baseline.get("description", ""), current["description"]
    return bool(before and after and before != after)


def aliases(job):
    strong = job_identity.strong_keys(job)
    key = job.get("job_key") or job_identity.identity_key(job)
    return list(dict.fromkeys([*strong, key]))


def rows(connection):
    return [dict(row) for row in connection.execute("SELECT * FROM result_jobs ORDER BY rowid")]


def before_state(row):
    return {name: row[name] for name in
            ("visibility", "reason", "dismissal_posting", "retained", "reconsidered")}


def event(connection, row, action, token=None, reason=""):
    connection.execute(
        "INSERT INTO result_events(result_key,batch_token,action,before_state,after_revision,reason,recorded_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (row["result_key"], token, action, json.dumps(before_state(row)), row["revision"] + 1,
         reason, northstar_db.now()))


def observe_report(report, db=None):
    """Remember postings, including suppressed ones, without altering the report or any historical tables."""
    with session(db) as connection, transaction(connection):
        for job in report.get("jobs", []):
            keys = aliases(job)
            matches = {row[0] for alias in keys for row in connection.execute(
                "SELECT result_key FROM result_aliases WHERE alias=?", (alias,))}
            primary = keys[0]
            if len(matches) > 1:
                raise ResultConflict("Posting identities conflict; existing result states were preserved.")
            key = next(iter(matches), primary)
            row = connection.execute("SELECT * FROM result_jobs WHERE result_key=?", (key,)).fetchone()
            # A reused URL with a genuinely new requisition must not inherit the old dismissal.
            if row is not None and primary.startswith("req|"):
                old_req = job_identity.requisition_key(json.loads(row["job"]).get("requisition_id"))
                new_req = job_identity.requisition_key(job.get("requisition_id"))
                if old_req and old_req != new_req:
                    key = primary
                    row = connection.execute("SELECT * FROM result_jobs WHERE result_key=?", (key,)).fetchone()
            if row is None:
                connection.execute("INSERT INTO result_jobs(result_key,job,changed_at) VALUES(?,?,?)",
                                   (key, json.dumps(job), northstar_db.now()))
            else:
                if row["visibility"] == "dismissed" and material_change(json.loads(row["dismissal_posting"]), job):
                    event(connection, row, "material_change", reason="Employer posting materially changed.")
                    connection.execute(
                        "UPDATE result_jobs SET visibility='active',revision=revision+1,"
                        "reconsidered='Employer posting changed since dismissal.',changed_at=? WHERE result_key=?",
                        (northstar_db.now(), key))
                if not job.get("carried_forward"):
                    connection.execute("UPDATE result_jobs SET job=? WHERE result_key=?", (json.dumps(job), key))
            for alias in keys:
                connection.execute("INSERT OR IGNORE INTO result_aliases(alias,result_key) VALUES(?,?)", (alias, key))


def result_report(report, db=None, confirmed_keys=()):
    """Project the latest results plus retained hidden/restored postings, without rewriting saved search data."""
    observe_report(report, db)
    with session(db) as connection:
        by_alias = dict(connection.execute("SELECT alias,result_key FROM result_aliases"))
        current = {by_alias.get(aliases(job)[0], by_alias.get(job["job_key"])): job
                   for job in report.get("jobs", [])}
        applied = set(confirmed_keys)
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name='lifecycle_events'").fetchone():
            applied.update(row[0] for row in connection.execute(
                "SELECT DISTINCT job_key FROM lifecycle_events WHERE to_status='Applied'"))
        applied_results = {by_alias[key] for key in applied if key in by_alias}
        saved = {row["result_key"]: row for row in rows(connection)}
        ordered = [saved[key] for key in current]
        ordered.extend(row for key, row in saved.items() if key not in current)
        jobs = []
        for row in ordered:
            key = row["result_key"]
            in_latest = key in current
            if not in_latest and row["visibility"] == "active" and not row["retained"]:
                continue
            job = dict(current[key]) if in_latest else json.loads(row["job"])
            job.update(result_key=key, result_visibility=row["visibility"], dismissal_reason=row["reason"],
                       result_revision=row["revision"], result_reconsidered=row["reconsidered"],
                       result_in_latest=in_latest,
                       result_applied=job.get("application_status") == "confirmed" or key in applied_results)
            jobs.append(job)
        return {**report, "jobs": jobs}


def selection(keys):
    if not isinstance(keys, list) or not 1 <= len(keys) <= MAX_SELECTION:
        raise ResultError(f"Select between 1 and {MAX_SELECTION} postings.")
    if any(not isinstance(key, str) or not key or len(key) > 2400 for key in keys):
        raise ResultError("Invalid posting selection.")
    if len(set(keys)) != len(keys):
        raise ResultError("Select each posting only once.")
    return keys


def manage(data, db=None):
    """Apply an atomic visibility action or undo; never mutate an application, run, watchlist or checkpoint."""
    if not isinstance(data, dict):
        raise ResultError("Expected one result action.")
    action = data.get("action")
    if action == "undo":
        return undo(data.get("undo_token"), db)
    states = {"dismiss": "dismissed", "archive": "archived", "clear": "cleared", "restore": "active"}
    if action not in states:
        raise ResultError("Choose dismiss, archive, clear or restore.")
    keys = selection(data.get("keys"))
    if (len(keys) > 1 or action == "clear") and data.get("confirmed") is not True:
        raise ResultError("Confirm this bulk result action first.")
    reason = data.get("reason", "")
    if not isinstance(reason, str) or len(reason) > MAX_REASON:
        raise ResultError(f"Dismissal reason must be text of at most {MAX_REASON} characters.")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", reason):
        raise ResultError("Dismissal reason contains unsupported control characters.")
    token = secrets.token_hex(32)
    with session(db) as connection, transaction(connection):
        chosen = []
        for key in keys:
            row = connection.execute("SELECT * FROM result_jobs WHERE result_key=?", (key,)).fetchone()
            if row is None:
                raise LookupError("A selected posting is not in the saved results. Reload and select again.")
            if action == "clear" and row["visibility"] != "active":
                raise ResultConflict("Clear Results only hides active results; reload this view first.")
            if row["visibility"] == states[action]:
                raise ResultConflict("A selected posting already has this state. Reload the results.")
            chosen.append(row)
        connection.execute("INSERT INTO result_batches(token,action,created_at) VALUES(?,?,?)",
                           (token, action, northstar_db.now()))
        for row in chosen:
            job = json.loads(row["job"])
            event(connection, row, action, token, reason.strip() if action == "dismiss" else "")
            baseline = json.dumps(posting(job)) if action == "dismiss" else row["dismissal_posting"]
            note = reason.strip() if action == "dismiss" else row["reason"]
            connection.execute(
                "UPDATE result_jobs SET visibility=?,reason=?,dismissal_posting=?,revision=revision+1,"
                "retained=?,reconsidered='',changed_at=? WHERE result_key=?",
                (states[action], note, baseline, int(action == "restore"), northstar_db.now(), row["result_key"]))
    message = ("Results cleared from this view, not deleted." if action == "clear" else
               f"{len(keys)} posting(s) {states[action] if action != 'restore' else 'restored'}.")
    return {"message": message, "undo_token": token, "count": len(keys)}


def undo(token, db=None):
    if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{64}", token):
        raise ResultError("Choose a valid undo action.")
    with session(db) as connection, transaction(connection):
        batch = connection.execute("SELECT * FROM result_batches WHERE token=?", (token,)).fetchone()
        if batch is None:
            raise LookupError("That undo action is not in the saved history.")
        if batch["undone_at"]:
            raise ResultConflict("This action was already undone.")
        events = list(connection.execute("SELECT * FROM result_events WHERE batch_token=? ORDER BY id", (token,)))
        for item in events:
            row = connection.execute("SELECT * FROM result_jobs WHERE result_key=?", (item["result_key"],)).fetchone()
            if row["revision"] != item["after_revision"]:
                raise ResultConflict("A posting changed after this action. Restore it individually instead.")
        for item in events:
            row = connection.execute("SELECT * FROM result_jobs WHERE result_key=?", (item["result_key"],)).fetchone()
            prior = json.loads(item["before_state"])
            event(connection, row, "undo", reason=f"Undid {batch['action']}.")
            connection.execute(
                "UPDATE result_jobs SET visibility=?,reason=?,dismissal_posting=?,retained=?,reconsidered=?,"
                "revision=revision+1,changed_at=? WHERE result_key=?",
                (prior["visibility"], prior["reason"], prior["dismissal_posting"],
                 1 if prior["visibility"] == "active" else prior["retained"], prior["reconsidered"],
                 northstar_db.now(), row["result_key"]))
        connection.execute("UPDATE result_batches SET undone_at=? WHERE token=?", (northstar_db.now(), token))
    return {"message": f"Undid {batch['action']} for {len(events)} posting(s).", "count": len(events)}
