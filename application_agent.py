"""Local application preparation, exact-snapshot approvals and fail-closed dispatch.

No network transport is installed. Employer adapters must be authorized, implement
fresh preflight and independent receipt verification, and be injected by trusted code.
User-entered URLs and model output can never install a transport or enable autonomy.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import threading
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import uuid
import copy
from functools import wraps
import logging

import application_lifecycle as lifecycle
import applied_jobs
import candidate_profile
import northstar_db
import resume_engine
import job_validation

MODES = ("manual", "assisted", "autonomous")
PUBLIC_JOB_FIELDS = ("job_key", "requisition_id", "url", "company", "title", "source",
                     "location", "description", "employer_posting", "posting_status")
MAX_AGE = timedelta(hours=24)
SCHEMA = """
CREATE TABLE application_agent_settings(
    id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL
);
CREATE TABLE application_agent_evidence(
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
    body TEXT NOT NULL, digest TEXT NOT NULL, recorded_at TEXT NOT NULL
);
CREATE TABLE application_agent_drafts(
    id TEXT PRIMARY KEY, job_key TEXT NOT NULL, identity TEXT NOT NULL,
    revision INTEGER NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX application_agent_queue ON application_agent_drafts(state);
CREATE TABLE application_agent_versions(
    draft_id TEXT NOT NULL REFERENCES application_agent_drafts(id),
    revision INTEGER NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
    resume BLOB NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(draft_id,revision)
);
CREATE TABLE application_agent_approvals(
    id INTEGER PRIMARY KEY AUTOINCREMENT, draft_id TEXT NOT NULL,
    revision INTEGER NOT NULL, digest TEXT NOT NULL, created_at TEXT NOT NULL,
    FOREIGN KEY(draft_id,revision) REFERENCES application_agent_versions(draft_id,revision)
);
CREATE TABLE application_agent_attempts(
    id TEXT PRIMARY KEY, identity TEXT NOT NULL UNIQUE,
    draft_id TEXT NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL,
    method TEXT NOT NULL, state TEXT NOT NULL, receipt TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY(draft_id,revision) REFERENCES application_agent_versions(draft_id,revision)
);
CREATE TABLE application_agent_audit(
    id INTEGER PRIMARY KEY AUTOINCREMENT, draft_id TEXT,
    event TEXT NOT NULL, body TEXT NOT NULL, recorded_at TEXT NOT NULL
);
"""
for _table in ("application_agent_evidence", "application_agent_versions",
               "application_agent_approvals", "application_agent_audit"):
    for _action in ("UPDATE", "DELETE"):
        SCHEMA += (f"CREATE TRIGGER {_table}_no_{_action.lower()} BEFORE {_action} ON {_table} "
                   f"BEGIN SELECT RAISE(ABORT,'{_table} is append-only'); END;\n")
    SCHEMA += (f"CREATE TRIGGER {_table}_no_replace BEFORE INSERT ON {_table} WHEN EXISTS("
               f"SELECT 1 FROM {_table} WHERE "
               + ("draft_id=NEW.draft_id AND revision=NEW.revision" if _table.endswith("versions")
                  else "id=NEW.id")
               + f") BEGIN SELECT RAISE(ABORT,'{_table} is append-only'); END;\n")
SCHEMA += """
CREATE TRIGGER application_agent_attempts_no_delete BEFORE DELETE ON application_agent_attempts
BEGIN SELECT RAISE(ABORT,'Application dispatch reservations cannot be deleted'); END;
CREATE TRIGGER application_agent_attempts_identity BEFORE UPDATE ON application_agent_attempts
WHEN NEW.id<>OLD.id OR NEW.identity<>OLD.identity OR NEW.draft_id<>OLD.draft_id
 OR NEW.revision<>OLD.revision OR NEW.digest<>OLD.digest OR NEW.method<>OLD.method OR NEW.created_at<>OLD.created_at
BEGIN SELECT RAISE(ABORT,'Application dispatch identity is immutable'); END;
CREATE TRIGGER application_agent_attempts_no_replace BEFORE INSERT ON application_agent_attempts
WHEN EXISTS(SELECT 1 FROM application_agent_attempts WHERE id=NEW.id OR identity=NEW.identity)
BEGIN SELECT RAISE(ABORT,'Application dispatch reservations cannot be replaced'); END;
"""
MIGRATIONS = [SCHEMA]
_LOCKS = {}
_LOCK_GUARD = threading.Lock()


class AgentError(ValueError):
    """Invalid application input or a safety gate that needs user attention."""


def audited_operation(function):
    @wraps(function)
    def call(db, *args, **kwargs):
        try:
            return function(db, *args, **kwargs)
        except AgentError as exc:
            draft_id = args[0] if function.__name__ in ("edit", "dispatch") and args else None
            if not isinstance(draft_id, str):
                draft_id = None
            try:
                with session(db) as connection, transaction(connection):
                    audit(connection, function.__name__ + "_paused", {"reason": str(exc)}, draft_id)
            except (OSError, sqlite3.Error) as audit_error:
                logging.error("Application denial audit could not be saved (%s).", type(audit_error).__name__)
            raise
    return call


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def text(value, label, maximum=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise AgentError(f"{label} must be nonempty text (maximum {maximum} characters).")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value):
        raise AgentError(f"{label} contains control characters.")
    return value.strip()


def defaults():
    return {"mode": "assisted", "emergency_stop": False,
            "policy": {"minimum_fit": 85, "employers": [], "job_families": [], "locations": [],
                       "minimum_base": 170000, "daily_limit": 1, "total_limit": 10},
            "autonomy_approval": None, "independent_validation": None}


@contextmanager
def session(db=None):
    owned = not isinstance(db, sqlite3.Connection)
    connection = northstar_db.connect(db) if owned else db
    try:
        northstar_db.migrate(connection, "application_agent", MIGRATIONS)
        northstar_db.migrate(connection, lifecycle.COMPONENT, lifecycle.MIGRATIONS)
        yield connection
    finally:
        if owned:
            connection.close()


@contextmanager
def transaction(connection):
    nested = connection.in_transaction
    connection.execute("SAVEPOINT application_agent" if nested else "BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if nested:
            connection.execute("ROLLBACK TO application_agent")
            connection.execute("RELEASE application_agent")
        else:
            connection.rollback()
        raise
    else:
        connection.execute("RELEASE application_agent") if nested else connection.commit()


def audit(connection, event, body, draft_id=None):
    connection.execute(
        "INSERT INTO application_agent_audit(draft_id,event,body,recorded_at) VALUES(?,?,?,?)",
        (draft_id, event, encode(body), northstar_db.now()))


def settings(db=None):
    with session(db) as connection:
        row = connection.execute("SELECT body FROM application_agent_settings WHERE id=1").fetchone()
        return json.loads(row[0]) if row else defaults()


def configure(db=None, *, mode=None, policy=None, emergency_stop=None):
    """User may configure rules but cannot supply approval/validation evidence here."""
    with session(db) as connection, transaction(connection):
        current = settings(connection)
        if policy is not None:
            if not isinstance(policy, dict) or set(policy) != set(defaults()["policy"]):
                raise AgentError("Provide all application rule fields.")
            for name, low, high in (("minimum_fit", 0, 100), ("minimum_base", 0, 2000000),
                                    ("daily_limit", 1, 100), ("total_limit", 1, 10000)):
                if type(policy[name]) is not int or not low <= policy[name] <= high:
                    raise AgentError(f"Invalid {name} rule.")
            for name in ("employers", "job_families", "locations"):
                if not isinstance(policy[name], list) or len(policy[name]) > 50:
                    raise AgentError(f"Invalid {name} rules.")
                policy[name] = [text(item, name, 200) for item in policy[name]]
            current.update(policy=policy, autonomy_approval=None, independent_validation=None)
        if mode is not None:
            if mode not in MODES:
                raise AgentError("Unknown application mode.")
            if mode == "autonomous" and not autonomy_ready(current):
                raise AgentError("Autonomous mode is locked: explicit approval and independent validation required.")
            current["mode"] = mode
        if emergency_stop is not None:
            if type(emergency_stop) is not bool:
                raise AgentError("Emergency stop must be a boolean.")
            current["emergency_stop"] = emergency_stop
        connection.execute("INSERT INTO application_agent_settings VALUES(1,?) "
                           "ON CONFLICT(id) DO UPDATE SET body=excluded.body", (encode(current),))
        audit(connection, "settings_changed", current)
        return current


def autonomy_ready(current):
    rule_hash = digest(current["policy"])
    return all(isinstance(current.get(name), dict)
               and current[name].get("policy_digest") == rule_hash
               and current[name].get("evidence")
               for name in ("autonomy_approval", "independent_validation"))


def approve_autonomy(db, policy_digest, evidence):
    """Explicit user consent only; not exposed as an automatic UI action."""
    with session(db) as connection, transaction(connection):
        current = settings(connection)
        if policy_digest != digest(current["policy"]):
            raise AgentError("The rules changed; consent must identify the exact current rules.")
        current["autonomy_approval"] = {"policy_digest": policy_digest,
                                       "evidence": text(evidence, "Explicit user approval"),
                                       "at": northstar_db.now()}
        connection.execute("INSERT INTO application_agent_settings VALUES(1,?) "
                           "ON CONFLICT(id) DO UPDATE SET body=excluded.body", (encode(current),))
        audit(connection, "autonomy_user_approval", current["autonomy_approval"])


def record_independent_validation(db, policy_digest, evidence):
    """Trusted offline integration hook, deliberately unavailable over HTTP.

    Mock tests are not independent validation. An operator must review the actual
    authorized workflow and record external validation before enabling autonomy.
    """
    with session(db) as connection, transaction(connection):
        current = settings(connection)
        if policy_digest != digest(current["policy"]):
            raise AgentError("Validation does not cover the current rules.")
        current["independent_validation"] = {"policy_digest": policy_digest,
                                             "evidence": text(evidence, "Independent validation"),
                                             "at": northstar_db.now()}
        connection.execute("INSERT INTO application_agent_settings VALUES(1,?) "
                           "ON CONFLICT(id) DO UPDATE SET body=excluded.body", (encode(current),))
        audit(connection, "independent_validation", current["independent_validation"])


def corpus_fingerprint(directory):
    files = sorted(Path(directory).glob("examples/*.docx"))
    if not files:
        raise AgentError("Verified career source documents are unavailable.")
    return {file.name: resume_engine.sha256_file(file) for file in files}


def evidence(connection, kind):
    row = connection.execute(
        "SELECT id,body FROM application_agent_evidence WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,)
    ).fetchone()
    return {"id": row["id"], **json.loads(row["body"])} if row else None


def add_evidence(connection, kind, body):
    cursor = connection.execute(
        "INSERT INTO application_agent_evidence(kind,body,digest,recorded_at) VALUES(?,?,?,?)",
        (kind, encode(body), digest(body), northstar_db.now()))
    audit(connection, "evidence_verified", {"kind": kind, "evidence_id": cursor.lastrowid})
    return cursor.lastrowid


def verify_candidate(db, facts, *, directory=None, review_attestation):
    """Explicit user review of factual fields AND the complete source résumé corpus."""
    directory = Path(directory or resume_engine.RESUME_DIRECTORY)
    if not isinstance(facts, dict) or not facts or len(facts) > 100:
        raise AgentError("Provide verified candidate facts.")
    clean = {}
    for key, item in facts.items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,59}", key):
            raise AgentError("Invalid candidate field identifier.")
        if not isinstance(item, dict) or set(item) != {"value", "evidence"}:
            raise AgentError("Each candidate fact needs a value and verification evidence.")
        clean[key] = {"value": text(item["value"], "Candidate value"),
                      "evidence": text(item["evidence"], "Candidate verification evidence")}
    if not {"name", "email"} <= set(clean):
        raise AgentError("Verified name and email are required.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", clean["email"]["value"]):
        raise AgentError("Invalid candidate email.")
    body = {"facts": clean, "corpus": corpus_fingerprint(directory),
            "attestation": text(review_attestation, "Career source review attestation")}
    with session(db) as connection, transaction(connection):
        return add_evidence(connection, "candidate", body)


def approve_template(db, track, *, directory=None, review_attestation):
    """Approve exact master AND authoritative formatting template bytes, never by filename alone."""
    directory = Path(directory or resume_engine.RESUME_DIRECTORY)
    if track not in resume_engine.TRACKS:
        raise AgentError("Unknown master track.")
    master = directory / resume_engine.TRACKS[track]["file"]
    authoritative = directory / "approved-govcio-template.docx"
    if not master.is_file() or not authoritative.is_file():
        raise AgentError("Approved master and authoritative GovCIO template are required; derived is not approved.")
    resume_engine.layout(resume_engine.read_document_xml(master))
    resume_engine.layout(resume_engine.read_document_xml(authoritative))
    body = {"track": track, "master_sha256": resume_engine.sha256_file(master),
            "authoritative_sha256": resume_engine.sha256_file(authoritative),
            "attestation": text(review_attestation, "Master/template review attestation")}
    with session(db) as connection, transaction(connection):
        return add_evidence(connection, f"template:{track}", body)


SENSITIVE = re.compile(
    r"\b(disabilit\w*|veteran|race|ethnic\w*|gender|sex|religio\w*|birth|medical|health|"
    r"citizen\w*|visa|sponsor\w*|work authoriz\w*|criminal|convict\w*|social security|ssn)\b", re.I)
LEGAL = re.compile(r"\b(certif\w*|attest\w*|agree|consent|acknowledge|signature|terms|truth\w*|accurate)\b", re.I)


def questions_schema(questions):
    if not isinstance(questions, list) or len(questions) > 100:
        raise AgentError("Provide the complete supported application question list.")
    clean, seen = [], set()
    for item in questions:
        if not isinstance(item, dict) or set(item) - {"id", "label", "required", "field", "kind", "options"}:
            raise AgentError("Invalid application question.")
        key = text(item.get("id"), "Question identifier", 100)
        if key in seen:
            raise AgentError("Duplicate question identifier.")
        seen.add(key)
        label = text(item.get("label"), "Question label")
        kind = item.get("kind", "ordinary")
        if kind not in ("ordinary", "sensitive", "legal"):
            raise AgentError("Unknown question kind.")
        if LEGAL.search(label):
            kind = "legal"
        elif SENSITIVE.search(label):
            kind = "sensitive"
        required = item.get("required", True)
        if type(required) is not bool:
            raise AgentError("Question required must be a boolean.")
        field = item.get("field", "")
        if not isinstance(field, str) or (field and not re.fullmatch(r"[a-z][a-z0-9_]{0,59}", field)):
            raise AgentError("Invalid candidate field mapping.")
        options = item.get("options", [])
        if not isinstance(options, list) or len(options) > 100:
            raise AgentError("Invalid question options.")
        clean.append({"id": key, "label": label, "kind": kind, "required": required, "field": field,
                      "options": [text(option, "Answer option", 500) for option in options]})
    return clean


def answers_snapshot(questions, candidate, answers=None):
    answers = answers or {}
    if not isinstance(answers, dict) or set(answers) - {q["id"] for q in questions}:
        raise AgentError("Answers must identify known application questions.")
    result = {}
    for question in questions:
        key, field = question["id"], question["field"]
        supplied = answers.get(key)
        fact = candidate["facts"].get(field) if field else None
        if supplied is not None:
            if not isinstance(supplied, dict) or set(supplied) != {"value", "evidence", "reviewed"}:
                raise AgentError("Each edited answer requires value, evidence and explicit review.")
            value = text(supplied["value"], "Answer", 5000)
            proof = text(supplied["evidence"], "Answer verification evidence")
            reviewed = supplied["reviewed"]
            if type(reviewed) is not bool:
                raise AgentError("Answer reviewed must be a boolean.")
            if fact and value != fact["value"]:
                raise AgentError("Answer conflicts with verified candidate information; resolve the candidate facts first.")
            result[key] = {"value": value, "evidence": proof, "reviewed": reviewed}
        elif fact and question["kind"] == "ordinary":
            result[key] = {**fact, "reviewed": True}
        if key in result and question["options"] and result[key]["value"] not in question["options"]:
            raise AgentError("Answer is not a supported option.")
    return result


def identity(job):
    company = re.sub(r"\s+", " ", str(job.get("company", "")).strip().casefold())
    requisition = str(job.get("requisition_id") or "").strip().casefold()
    if company and requisition:
        return digest({"employer": company, "requisition": requisition})
    url = safe_url(job.get("url"))
    parsed = urlsplit(url)
    if not company or not url:
        raise AgentError("Verified employer and canonical posting identity are required.")
    known_posting = applied_jobs.job_key(url)
    if known_posting:
        return digest({"employer": company, "posting": known_posting})
    # Preserve requisition query parameters; discard only known tracking parameters.
    query = urlencode(sorted((key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                             if not key.lower().startswith("utm_") and key.lower() not in ("gclid", "fbclid")))
    return digest({"employer": company, "url": urlunsplit((parsed.scheme, parsed.netloc.lower(),
                                                         parsed.path.rstrip("/"), query, ""))})


def job_binding(job):
    bound = copy.deepcopy(job)
    if isinstance(bound.get("application_posting"), dict):
        bound["application_posting"].pop("checked_at", None)
    return bound


def public_posting(job):
    return {key: job[key] for key in PUBLIC_JOB_FIELDS if key in job}


def safe_url(value):
    if not isinstance(value, str) or re.search(r"[\x00-\x20]", value):
        return ""
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme == "https" and parsed.hostname and not (
            parsed.username or parsed.password) else ""
    except ValueError:
        return ""


def eligibility(job, profile, *, at=None):
    """Objective evidence gates, independent of fit total; saved data is never freshness proof."""
    at = at or datetime.now(timezone.utc)
    blockers = []
    validation = job.get("validation") or {}
    location, pay = validation.get("location", {}), validation.get("pay", {})
    fit = job.get("fit") or {}
    if not safe_url(job.get("url")) or not job.get("employer_posting"):
        blockers.append("An authorized employer posting is required.")
    if validation.get("posting") != "listed":
        blockers.append("The active employer screening does not verify an open posting.")
    if location.get("status") != "verified":
        blockers.append("Geographic eligibility is unresolved.")
    if pay.get("status") not in ("meets", "overlaps") or type(pay.get("low")) not in (int, float) \
            or not math.isfinite(pay["low"]) or pay["low"] < profile["compensation"]["minimum_base"]:
        blockers.append("Verified compensation does not meet the minimum base requirement.")
    if job.get("application_status") != "user_not_applied":
        blockers.append("Application history must be explicitly verified as not applied.")
    if fit.get("exclusions") or fit.get("blockers") or fit.get("recommendation") in (
            "SKIP", "ALREADY APPLIED", "NEEDS VERIFICATION") or validation.get("lane") == "excluded":
        blockers.append("Qualification blockers require resolution; fit score cannot override them.")
    posting = job.get("application_posting") or {}
    try:
        checked = datetime.fromisoformat(posting.get("checked_at", ""))
        fresh = checked.tzinfo is not None and timedelta(0) <= at - checked <= MAX_AGE
    except (ValueError, TypeError):
        fresh = False
    if posting.get("available") is not True or not fresh or not posting.get("evidence"):
        blockers.append("Posting availability must be checked within 24 hours with evidence.")
    if job.get("conflicts"):
        blockers.append("Conflicting job evidence requires review.")
    return blockers


def source_state(connection, track, directory):
    candidate, template = evidence(connection, "candidate"), evidence(connection, f"template:{track}")
    if not candidate:
        raise AgentError("Verified candidate information and reviewed career sources are required.")
    if not template:
        raise AgentError("The selected master/template has not been explicitly approved.")
    if candidate["corpus"] != corpus_fingerprint(directory):
        raise AgentError("Career sources changed; verify candidate evidence again.")
    master = directory / resume_engine.TRACKS[track]["file"]
    authoritative = directory / "approved-govcio-template.docx"
    if not master.is_file() or not authoritative.is_file() or (
            template["master_sha256"] != resume_engine.sha256_file(master)
            or template["authoritative_sha256"] != resume_engine.sha256_file(authoritative)):
        raise AgentError("Approved template bytes changed or are missing; approve them again.")
    return candidate, template


def get_draft(db, draft_id):
    with session(db) as connection:
        row = connection.execute(
            "SELECT d.*,v.body,v.digest,v.created_at AS version_created_at FROM application_agent_drafts d "
            "JOIN application_agent_versions v ON d.id=v.draft_id AND d.revision=v.revision WHERE d.id=?",
            (draft_id,)).fetchone()
        if row is None:
            raise AgentError("Unknown application draft.")
        result = dict(row)
        result["snapshot"] = json.loads(result.pop("body"))
        return result


def queue(db=None):
    with session(db) as connection:
        ids = connection.execute("SELECT id FROM application_agent_drafts ORDER BY created_at DESC LIMIT 500").fetchall()
        return [get_draft(connection, row["id"]) for row in ids]


def history(db=None, draft_id=None):
    with session(db) as connection:
        rows = connection.execute("SELECT * FROM application_agent_audit "
                                  + ("WHERE draft_id=? " if draft_id else "")
                                  + "ORDER BY id", (draft_id,) if draft_id else ()).fetchall()
        return [{**dict(row), "body": json.loads(row["body"])} for row in rows]


def write_version(connection, draft_id, revision, snapshot, resume):
    fingerprint = digest(snapshot)
    connection.execute("INSERT INTO application_agent_versions VALUES(?,?,?,?,?,?)",
                       (draft_id, revision, encode(snapshot), fingerprint, resume, northstar_db.now()))
    connection.execute("UPDATE application_agent_drafts SET revision=?,state='review' WHERE id=?",
                       (revision, draft_id))
    audit(connection, "snapshot_saved", {"revision": revision, "digest": fingerprint,
                                        "snapshot": snapshot}, draft_id)
    return get_draft(connection, draft_id)


@audited_operation
def prepare(db, job, profile, questions, *, directory=None, renderer=None, track=None, method="manual",
            questions_attestation=""):
    directory = Path(directory or resume_engine.RESUME_DIRECTORY)
    track = track or resume_engine.select_track(job, resume_engine.family_tracks_from_profile(profile))[0]
    if track not in resume_engine.TRACKS:
        raise AgentError("Unknown master track.")
    method = text(method, "Application method", 100)
    questions = questions_schema(questions)
    inventory = text(questions_attestation, "Complete application form/question review attestation")
    blockers = eligibility(job, profile)
    if blockers:
        raise AgentError(" ".join(blockers))
    with session(db) as connection:
        candidate, template = source_state(connection, track, directory)
        duplicates = duplicate_blockers(connection, identity(job), job["job_key"])
        if duplicates:
            raise AgentError(" ".join(duplicates))
    result = resume_engine.generate(job, directory=directory, database=db, renderer=renderer, track=track)
    if result["status"] != "ready_for_review":
        raise AgentError("Tailored resume did not pass factual, format and page-count validation.")
    path = Path(result["docx"])
    resume = path.read_bytes()
    with session(db) as connection, transaction(connection):
        current_candidate, current_template = source_state(connection, track, directory)
        if (candidate, template) != (current_candidate, current_template):
            raise AgentError("Evidence changed during preparation; prepare again.")
        duplicates = duplicate_blockers(connection, identity(job), job["job_key"])
        if duplicates:
            raise AgentError(" ".join(duplicates))
        audit_file = json.loads(Path(result["audit"]).read_text("utf-8"))
        if audit_file["master"]["sha256"] != template["master_sha256"]:
            raise AgentError("Generated resume used a different master.")
        lifecycle.track_job(connection, job)
        draft_id = uuid.uuid4().hex
        connection.execute("INSERT INTO application_agent_drafts VALUES(?,?,?,1,'review',?)",
                           (draft_id, job["job_key"], identity(job), northstar_db.now()))
        snapshot = {"job": job, "profile_digest": candidate_profile.fingerprint(profile),
                    "candidate": candidate, "template": template, "questions": questions,
                    "answers": answers_snapshot(questions, candidate), "method": method,
                    "questions_attestation": inventory,
                    "resume": {"version": result["version"], "track": track, "path": str(path),
                               "sha256": hashlib.sha256(resume).hexdigest(), "audit": audit_file},
                    "mode": settings(connection)["mode"]}
        return write_version(connection, draft_id, 1, snapshot, resume)


@audited_operation
def edit(db, draft_id, expected_digest, answers):
    with session(db) as connection, transaction(connection):
        draft = get_draft(connection, draft_id)
        if draft["digest"] != expected_digest:
            raise AgentError("The draft changed; reload before editing.")
        if connection.execute("SELECT 1 FROM application_agent_attempts WHERE identity=?",
                              (draft["identity"],)).fetchone():
            raise AgentError("A dispatch exists; submitted or uncertain snapshots cannot be edited.")
        snapshot = draft["snapshot"]
        snapshot["answers"] = answers_snapshot(snapshot["questions"], snapshot["candidate"], answers)
        row = connection.execute("SELECT resume FROM application_agent_versions WHERE draft_id=? AND revision=?",
                                 (draft_id, draft["revision"])).fetchone()
        result = write_version(connection, draft_id, draft["revision"] + 1, snapshot, row[0])
        audit(connection, "approval_invalidated", {"reason": "Answers edited."}, draft_id)
        return result


def confirmed_alias(connection, canonical_identity, job_key):
    rows = connection.execute(
        "SELECT a.employer,a.requisition_id,a.posting_url FROM lifecycle_applications a WHERE a.job_key<>? "
        "AND EXISTS(SELECT 1 FROM lifecycle_events e WHERE e.job_key=a.job_key AND e.to_status='Applied')",
        (job_key,)).fetchall()
    for app in rows:
        try:
            same = identity({"company": app["employer"], "requisition_id": app["requisition_id"],
                             "url": app["posting_url"]}) == canonical_identity
        except AgentError:
            same = False
        if same:
            return True
    return False


def duplicate_blockers(connection, canonical_identity, job_key):
    blockers = []
    if not lifecycle.can_apply(connection, job_key)[0]:
        blockers.append("This requisition already has an application in its lifecycle history.")
    if confirmed_alias(connection, canonical_identity, job_key):
        blockers.append("Another source has a confirmed application to this requisition.")
    if connection.execute("SELECT 1 FROM application_agent_attempts WHERE identity=?",
                          (canonical_identity,)).fetchone():
        blockers.append("A dispatch already exists for this employer posting; reconcile it, never blindly retry.")
    return blockers


def draft_blockers(connection, draft, job, profile, directory):
    snapshot = draft["snapshot"]
    blockers = eligibility(job, profile)
    if digest(job_binding(job)) != digest(job_binding(snapshot["job"])) \
            or candidate_profile.fingerprint(profile) != snapshot["profile_digest"]:
        blockers.append("Job evidence or candidate preferences changed; prepare a new snapshot.")
    try:
        candidate, template = source_state(connection, snapshot["resume"]["track"], directory)
        if candidate != snapshot["candidate"] or template != snapshot["template"]:
            blockers.append("Candidate/template verification changed; prepare again.")
        path = Path(snapshot["resume"]["path"])
        if not path.is_file() or resume_engine.sha256_file(path) != snapshot["resume"]["sha256"]:
            blockers.append("Resume artifact changed or is unavailable; regenerate and review.")
    except (AgentError, OSError) as exc:
        blockers.append(str(exc))
    for question in snapshot["questions"]:
        answer = snapshot["answers"].get(question["id"])
        if (question["required"] and not answer) or (answer and not answer["reviewed"]):
            blockers.append(f"Unresolved question: {question['label']}")
        if question["kind"] != "ordinary" and not answer:
            blockers.append(f"Explicit review needed for {question['kind']} question: {question['label']}")
    blockers.extend(duplicate_blockers(connection, draft["identity"], draft["job_key"]))
    return blockers


@audited_operation
def approve(db, selections, jobs, profile, *, directory=None):
    """Bulk approval is all-or-nothing, each item identifies the reviewed exact digest."""
    directory = Path(directory or resume_engine.RESUME_DIRECTORY)
    if not isinstance(selections, list) or not 1 <= len(selections) <= 100:
        raise AgentError("Select 1 to 100 reviewed applications.")
    with session(db) as connection, transaction(connection):
        drafts, seen = [], set()
        for selection in selections:
            if not isinstance(selection, dict) or set(selection) != {"id", "digest"}:
                raise AgentError("Each approval needs its reviewed draft ID and digest.")
            draft = get_draft(connection, selection["id"])
            if draft["id"] in seen:
                raise AgentError("Duplicate approval selection.")
            seen.add(draft["id"])
            if draft["digest"] != selection["digest"]:
                raise AgentError("Stale approval: the reviewed snapshot changed.")
            job = jobs.get(draft["job_key"])
            if not job:
                raise AgentError("Posting is unavailable in the current saved report.")
            blockers = draft_blockers(connection, draft, job, profile, directory)
            if blockers:
                raise AgentError(" ".join(blockers))
            drafts.append(draft)
        for draft in drafts:
            connection.execute("INSERT INTO application_agent_approvals(draft_id,revision,digest,created_at) "
                               "VALUES(?,?,?,?)", (draft["id"], draft["revision"], draft["digest"], northstar_db.now()))
            connection.execute("UPDATE application_agent_drafts SET state='approved' WHERE id=?", (draft["id"],))
            audit(connection, "user_approved", {"revision": draft["revision"], "digest": draft["digest"]}, draft["id"])
        return [get_draft(connection, draft["id"]) for draft in drafts]


@dataclass(frozen=True)
class Receipt:
    state: str  # confirmed, failed (known rejection), or unconfirmed (possible transmission)
    evidence: str = ""
    confirmation_id: str = ""


class Transport:
    """Trusted adapter contract. Never solve CAPTCHA, authenticate, or evade access controls."""
    name = "unavailable"
    authorized = False
    independently_validated = False

    def preflight(self, job, questions):
        """Return fresh job evidence and ALL current form questions, or raise AgentError.

        Inputs contain only public posting/form metadata, never fit scores, career
        excerpts, candidate facts, answers or resume bytes. Return public posting
        fields plus application_posting {available,checked_at,evidence}.
        Do not transmit candidate data during preflight.
        """
        raise AgentError("Unsupported employer method; prepare manually instead.")

    def submit(self, snapshot, resume_bytes, idempotency_key):
        raise AgentError("No authorized application transport is installed.")

    def verify(self, receipt, snapshot, idempotency_key):
        """Verify employer receipt against requisition and submitted payload, not HTTP success alone."""
        return False


def policy_blockers(connection, current, snapshot):
    if not autonomy_ready(current):
        return ["Autonomous submission lacks explicit approval and independent validation."]
    policy, job = current["policy"], snapshot["job"]
    fit = (job.get("fit") or {}).get("total")
    blockers = []
    if type(fit) not in (int, float) or not math.isfinite(fit) or fit < policy["minimum_fit"]:
        blockers.append("Fit does not meet autonomous minimum.")
    if job.get("company", "").casefold() not in {value.casefold() for value in policy["employers"]}:
        blockers.append("Employer is not explicitly approved.")
    if not set(job.get("job_families", [])) & set(policy["job_families"]):
        blockers.append("Job family is not explicitly approved.")
    if job.get("location", "").casefold() not in {value.casefold() for value in policy["locations"]}:
        blockers.append("Geography is not explicitly approved.")
    if job.get("validation", {}).get("pay", {}).get("low", 0) < policy["minimum_base"]:
        blockers.append("Compensation does not meet autonomous minimum.")
    counts = connection.execute("SELECT COUNT(*) AS total, SUM(created_at>=?) AS today "
                                "FROM application_agent_attempts",
                                (datetime.now(timezone.utc).date().isoformat(),)).fetchone()
    if counts["total"] >= policy["total_limit"] or (counts["today"] or 0) >= policy["daily_limit"]:
        blockers.append("Application limit reached.")
    if any(question["kind"] != "ordinary" for question in snapshot["questions"]):
        blockers.append("Sensitive/legal questions require assisted user review, not autonomous transmission.")
    return blockers


def _dispatch_lock(db):
    key = str(Path(db or northstar_db.DATABASE).resolve()) if not isinstance(db, sqlite3.Connection) else id(db)
    with _LOCK_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def manual_receipt(confirmation, expected_digest):
    if not isinstance(confirmation, dict) or set(confirmation) != {
            "evidence", "confirmation_id", "submitted_digest", "reviewed"}:
        raise AgentError("Provide reviewed employer confirmation and the exact submitted snapshot.")
    if confirmation["reviewed"] is not True or confirmation["submitted_digest"] != expected_digest:
        raise AgentError("Explicit review must confirm the exact submitted resume and answers.")
    return Receipt("confirmed", text(confirmation["evidence"], "Employer confirmation evidence"),
                   text(confirmation["confirmation_id"], "Employer confirmation ID", 300))


def finish_attempt(connection, draft, attempt_id, receipt, method, mode):
    snapshot = draft["snapshot"]
    manual = method == "manual_user_verified"
    if receipt.state == "confirmed":
        if not lifecycle.can_apply(connection, draft["job_key"])[0] \
                or confirmed_alias(connection, draft["identity"], draft["job_key"]):
            receipt = Receipt("unconfirmed", "Lifecycle changed; reconcile employer confirmation without reapplying.")
        else:
            lifecycle.attach_resume(connection, draft["job_key"],
                                    f"v{snapshot['resume']['version']}-{snapshot['resume']['track']}",
                                    Path(snapshot["resume"]["path"]).name, snapshot["resume"]["sha256"])
            app = lifecycle.get_application(connection, draft["job_key"])
            # Existing lifecycle actor=user represents explicit consent; the agent audit
            # separately records receipt origin and operating mode, including rule consent.
            lifecycle.set_status(connection, draft["job_key"], "Applied", actor="user", source="application-agent",
                                 reason=("User reviewed manual employer confirmation for the exact approved application."
                                         if manual else
                                         "Authorized transport verified employer confirmation for the exact approved application."),
                                 force="Applied" not in app["allowed_next"])
    body = {"state": receipt.state, "evidence": receipt.evidence, "confirmation_id": receipt.confirmation_id,
            "submitted_digest": draft["digest"], "confirmation_method": method, "operating_mode": mode}
    connection.execute("UPDATE application_agent_attempts SET state=?,receipt=? WHERE id=?",
                       (receipt.state, encode(body), attempt_id))
    connection.execute("UPDATE application_agent_drafts SET state=? WHERE id=?", (receipt.state, draft["id"]))
    audit(connection, "dispatch_" + receipt.state, {"attempt_id": attempt_id, **body}, draft["id"])
    return {"attempt_id": attempt_id, **body}


@audited_operation
def confirm_manual(db, draft_id, expected_digest, confirmation):
    """Record/reconcile a historical user-verified receipt; never dispatch anything.

    Closed, cleared or missing discovery results do not erase an actual employer
    receipt. Only the previously approved exact snapshot can be confirmed.
    """
    receipt = manual_receipt(confirmation, expected_digest)
    with session(db) as connection, transaction(connection):
        draft = get_draft(connection, draft_id)
        if draft["digest"] != expected_digest:
            raise AgentError("Stale snapshot: record the exact application that was actually submitted.")
        snapshot = draft["snapshot"]
        approval = connection.execute(
            "SELECT 1 FROM application_agent_approvals WHERE draft_id=? AND revision=? AND digest=?",
            (draft_id, draft["revision"], expected_digest)).fetchone()
        if not approval:
            raise AgentError("This exact snapshot was not approved; use the existing lifecycle panel for other history.")
        existing = connection.execute("SELECT * FROM application_agent_attempts WHERE identity=?",
                                      (draft["identity"],)).fetchone()
        if existing:
            if existing["draft_id"] != draft_id or existing["digest"] != expected_digest:
                raise AgentError("Another application snapshot owns this requisition; reconcile that original draft.")
            if existing["state"] == "confirmed":
                return {"attempt_id": existing["id"], **json.loads(existing["receipt"])}
            if existing["state"] == "failed":
                raise AgentError("A known rejection conflicts with this receipt; resolve the conflicting history first.")
            attempt_id = existing["id"]
        else:
            if draft["state"] != "approved":
                raise AgentError("A current approved snapshot is required for manual receipt recording.")
            if not lifecycle.can_apply(connection, draft["job_key"])[0] \
                    or confirmed_alias(connection, draft["identity"], draft["job_key"]):
                raise AgentError("This requisition already has a confirmed application.")
            attempt_id = uuid.uuid4().hex
            connection.execute("INSERT INTO application_agent_attempts "
                               "(id,identity,draft_id,revision,digest,method,state,created_at) "
                               "VALUES(?,?,?,?,?,'manual','unconfirmed',?)",
                               (attempt_id, draft["identity"], draft_id, draft["revision"],
                                expected_digest, northstar_db.now()))
        audit(connection, "manual_receipt_reviewed",
              {"attempt_id": attempt_id, "digest": expected_digest, "snapshot": snapshot}, draft_id)
        return finish_attempt(connection, draft, attempt_id, receipt, "manual_user_verified", settings(connection)["mode"])


@audited_operation
def dispatch(db, draft_id, expected_digest, job, profile, *, directory=None, transport=None,
             manual_confirmation=None):
    """Reserve once before external effects. Crashes/timeouts keep the reservation unconfirmed.

    Manual confirmation records the user's reviewed employer receipt, not a simulated
    network submission. Existing lifecycle APIs retain their user-only Applied guard.
    """
    directory = Path(directory or resume_engine.RESUME_DIRECTORY)
    manual = manual_confirmation is not None
    if manual:
        receipt = manual_receipt(manual_confirmation, expected_digest)
    elif not transport or transport.authorized is not True:
        raise AgentError("No authorized employer transport is installed. Use manual preparation and confirmation.")
    with _dispatch_lock(db):
        with session(db) as connection, transaction(connection):
            draft = get_draft(connection, draft_id)
            current = settings(connection)
            if current["emergency_stop"]:
                raise AgentError("Emergency stop is active; no application may be dispatched.")
            if draft["digest"] != expected_digest:
                raise AgentError("Stale approval: the reviewed snapshot changed.")
            existing = connection.execute("SELECT * FROM application_agent_attempts WHERE draft_id=? AND digest=?",
                                          (draft_id, expected_digest)).fetchone()
            if existing:
                return {"attempt_id": existing["id"], "state": existing["state"],
                        **json.loads(existing["receipt"])}
            snapshot = draft["snapshot"]
            if not manual and (current["mode"] == "manual" or snapshot["method"] != transport.name):
                raise AgentError("Application mode/method does not authorize this transport.")
            blockers = draft_blockers(connection, draft, job, profile, directory)
            autonomous = not manual and current["mode"] == "autonomous"
            if autonomous:
                blockers += policy_blockers(connection, current, snapshot)
                if transport.independently_validated is not True:
                    blockers.append("This transport has not been independently validated.")
            else:
                approval = connection.execute(
                    "SELECT 1 FROM application_agent_approvals WHERE draft_id=? AND revision=? AND digest=?",
                    (draft_id, draft["revision"], expected_digest)).fetchone()
                if not approval or draft["state"] != "approved":
                    blockers.append("User approval of this exact snapshot is required.")
            if not blockers and not manual:
                fresh_public, fresh_questions = transport.preflight(public_posting(job), snapshot["questions"])
                if not isinstance(fresh_public, dict) or set(fresh_public) - (
                        set(PUBLIC_JOB_FIELDS) | {"application_posting"}):
                    raise AgentError("Invalid authorized transport preflight evidence.")
                if digest(public_posting(fresh_public)) != digest(public_posting(job)) \
                        or questions_schema(fresh_questions) != snapshot["questions"]:
                    blockers.append("Employer evidence or application questions changed; prepare and review again.")
                fresh_job = {**job, **fresh_public}
                fresh_job["application_posting"] = fresh_public.get("application_posting", {})
                fresh_job["validation"] = job_validation.screen(fresh_job, job.get("user_review"))
                blockers += eligibility(fresh_job, profile)
                audit(connection, "transport_preflight", {"method": transport.name, "job": fresh_public,
                                                          "questions": fresh_questions}, draft_id)
            if blockers:
                audit(connection, "dispatch_blocked", {"blockers": blockers}, draft_id)
                # Preserve the blocked event while leaving the state unchanged.
                error = AgentError(" ".join(blockers))
            else:
                error = None
                attempt_id = uuid.uuid4().hex
                connection.execute("INSERT INTO application_agent_attempts "
                                   "(id,identity,draft_id,revision,digest,method,state,created_at) "
                                   "VALUES(?,?,?,?,?,?,'unconfirmed',?)",
                                   (attempt_id, draft["identity"], draft_id, draft["revision"], expected_digest,
                                    "manual" if manual else transport.name, northstar_db.now()))
                connection.execute("UPDATE application_agent_drafts SET state='unconfirmed' WHERE id=?", (draft_id,))
                audit(connection, "dispatch_reserved", {"attempt_id": attempt_id, "digest": expected_digest,
                                                        "snapshot": snapshot}, draft_id)
                resume = connection.execute(
                    "SELECT resume FROM application_agent_versions WHERE draft_id=? AND revision=?",
                    (draft_id, draft["revision"])).fetchone()[0]
        if error:
            raise error
        if not manual:
            try:
                # A separate emergency-stop write can win after reservation, before transmission.
                if settings(db)["emergency_stop"]:
                    receipt = Receipt("failed", "Emergency stop prevented transmission.")
                else:
                    receipt = transport.submit(snapshot, resume, attempt_id)
                if not isinstance(receipt, Receipt) or receipt.state not in ("confirmed", "failed", "unconfirmed"):
                    receipt = Receipt("unconfirmed", "Transport returned invalid confirmation.")
                elif receipt.state == "confirmed" and (not receipt.confirmation_id or not receipt.evidence
                                                       or transport.verify(receipt, snapshot, attempt_id) is not True):
                    receipt = Receipt("unconfirmed", "Employer confirmation could not be independently verified.")
            except Exception as exc:
                # External side effects may already have happened. Never retry or claim success.
                receipt = Receipt("unconfirmed", f"Transport outcome uncertain ({type(exc).__name__}); check employer.")
        with session(db) as connection, transaction(connection):
            return finish_attempt(connection, draft, attempt_id, receipt,
                                  "manual_user_verified" if manual else "authorized_transport", current["mode"])


def stored_resume(db, draft_id, revision):
    """Download immutable revision bytes even after a generated source file changes."""
    if not isinstance(draft_id, str) or not re.fullmatch(r"[a-f0-9]{32}", draft_id) \
            or type(revision) is not int or revision < 1:
        raise AgentError("Select an application draft and positive revision.")
    with session(db) as connection:
        row = connection.execute("SELECT resume,body FROM application_agent_versions WHERE draft_id=? AND revision=?",
                                 (draft_id, revision)).fetchone()
        if not row:
            raise AgentError("The application resume snapshot does not exist.")
        return row["resume"], json.loads(row["body"])["resume"]
