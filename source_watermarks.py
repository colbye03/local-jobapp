"""Per-source run watermarks, missed-run detection, retries and operations data.

Every attempt of every source is appended to ``source_runs``; ``source_watermarks`` holds the current state per
source. Only a *complete* (``success``) run advances a source's watermark; ``partial`` and failed runs are
recorded but never move it, and a failed source is never read as "zero jobs" (retrieved is NULL and the last
good counts are kept). Pass ``db`` as a path, an open connection from ``open_database``, or nothing for the
default ``northstar.sqlite3``.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import math
import random
import sqlite3
import sys
import time
from zoneinfo import ZoneInfo

import northstar_db
import source_coverage

COMPONENT = "watermarks"
DATABASE = northstar_db.DATABASE
TIMEZONE = "America/Chicago"
SLOTS = (8, 12, 17)
DEFAULT_STALE_AFTER = timedelta(hours=24)
RECOVERY_WINDOW = timedelta(days=14)
MAX_CONSECUTIVE_FAILURES = 5
STATUSES = ("success", "partial", "failure")
INTERRUPTED = "Run did not finish; the process ended before recording an outcome."
COVERAGE_STATUS = {"searched": "success", "partial": "partial", "failed": "failure", "deferred": "failure"}

MIGRATIONS = ["""
CREATE TABLE source_runs(
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK(status IN ('running', 'success', 'partial', 'failure', 'interrupted')),
    retrieved INTEGER,
    processed INTEGER,
    failed_requests INTEGER,
    duration_seconds REAL,
    window_start TEXT,
    window_end TEXT,
    checkpoint TEXT,
    error TEXT
);
CREATE INDEX source_runs_by_source ON source_runs(source, id);
CREATE TABLE source_watermarks(
    source TEXT PRIMARY KEY,
    last_attempt_at TEXT NOT NULL,
    last_status TEXT NOT NULL,
    last_success_at TEXT,
    last_partial_at TEXT,
    window_start TEXT,
    window_end TEXT,
    checkpoint TEXT,
    retrieved INTEGER,
    processed INTEGER,
    failed_requests INTEGER,
    duration_seconds REAL,
    good_retrieved INTEGER,
    good_processed INTEGER,
    error TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    retry_status TEXT NOT NULL DEFAULT 'none'
);
CREATE TABLE cycle_runs(
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK(status IN ('running', 'succeeded', 'partial', 'failed', 'interrupted')),
    stages TEXT NOT NULL DEFAULT '[]',
    error TEXT
);
CREATE INDEX cycle_runs_by_start ON cycle_runs(started_at);
"""]

WATERMARK_COLUMNS = (
    "source", "last_attempt_at", "last_status", "last_success_at", "last_partial_at", "window_start",
    "window_end", "checkpoint", "retrieved", "processed", "failed_requests", "duration_seconds",
    "good_retrieved", "good_processed", "error", "consecutive_failures", "retry_status",
)


def open_database(path=None):
    connection = northstar_db.connect(path)
    northstar_db.migrate(connection, COMPONENT, MIGRATIONS)
    return connection


@contextmanager
def _session(db):
    if isinstance(db, sqlite3.Connection):
        northstar_db.migrate(db, COMPONENT, MIGRATIONS)
        yield db
        return
    connection = open_database(db)
    try:
        yield connection
    finally:
        connection.close()


@contextmanager
def _transaction(connection):
    if connection.in_transaction:
        yield
        return
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.rollback()
        raise
    connection.commit()


def _fetch(connection, sql, params=()):
    cursor = connection.execute(sql, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _first(connection, sql, params=()):
    rows = _fetch(connection, sql, params)
    return rows[0] if rows else None


def _dt(value=None):
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value):
    return None if value is None else _dt(value).isoformat(timespec="microseconds")


def guarded(function, *args, default=None, **kwargs):
    """Run bookkeeping that must never stop a job search; report failures on stderr and return ``default``."""
    try:
        return function(*args, **kwargs)
    except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
        print(f"Watermark bookkeeping failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return default


def backoff_delays(attempts, base_delay=1.0, max_delay=60.0):
    """Delays slept between ``attempts`` tries: base, 2*base, 4*base ... capped at ``max_delay``."""
    return [min(base_delay * 2 ** number, max_delay) for number in range(max(attempts - 1, 0))]


def with_retries(fn, attempts=3, base_delay=1.0, sleep=time.sleep, retry_on=(Exception,),
                 max_delay=60.0, jitter=0.0, rng=random.random, on_retry=None):
    """Call ``fn`` up to ``attempts`` times, sleeping with exponential backoff between failures.

    ``jitter=0`` (default) is deterministic; a positive fraction adds up to that share of each delay.
    The last exception is re-raised once the attempts are exhausted.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except retry_on as exc:
            if attempt == attempts:
                raise
            delay = min(base_delay * 2 ** (attempt - 1), max_delay)
            delay += delay * jitter * rng()
            if on_retry:
                on_retry(attempt, exc, delay)
            sleep(delay)


def _interrupt_stale(connection, source, finished):
    for stale in _fetch(connection, "SELECT * FROM source_runs WHERE source=? AND status='running'", (source,)):
        _settle(connection, stale, "interrupted", finished, error=INTERRUPTED, duration=None)


def _settle(connection, run, status, finished, retrieved=None, processed=None, failed_requests=None,
            window_start=None, window_end=None, error=None, checkpoint=None, duration=False):
    started = _dt(run["started_at"])
    if duration is False:
        duration = max(0.0, (finished - started).total_seconds())
    current = _first(connection, "SELECT * FROM source_watermarks WHERE source=?", (run["source"],)) or {}
    if status == "success":
        window_end = _iso(window_end or started)
        window_start = _iso(window_start) or window_end
        error = None
    else:
        window_start, window_end = _iso(window_start), _iso(window_end)
    connection.execute(
        "UPDATE source_runs SET finished_at=?, status=?, retrieved=?, processed=?, failed_requests=?, "
        "duration_seconds=?, window_start=?, window_end=?, checkpoint=?, error=? WHERE id=?",
        (_iso(finished), status, retrieved, processed, failed_requests, duration, window_start, window_end,
         checkpoint, error, run["id"]),
    )
    returned_data = status in ("success", "partial")
    failures = 0 if status == "success" else current.get("consecutive_failures", 0) + (not returned_data)
    new = {
        "source": run["source"],
        "last_attempt_at": _iso(started),
        "last_status": status,
        "last_success_at": _iso(finished) if status == "success" else current.get("last_success_at"),
        "last_partial_at": _iso(finished) if status == "partial" else current.get("last_partial_at"),
        "window_start": current.get("window_start"),
        "window_end": current.get("window_end"),
        "checkpoint": checkpoint if status == "success" or checkpoint is not None else current.get("checkpoint"),
        "retrieved": retrieved,
        "processed": processed,
        "failed_requests": failed_requests,
        "duration_seconds": duration,
        "good_retrieved": retrieved if returned_data and retrieved is not None else current.get("good_retrieved"),
        "good_processed": processed if returned_data and processed is not None else current.get("good_processed"),
        "error": error,
        "consecutive_failures": failures,
        "retry_status": ("none" if status == "success" else
                         "exhausted" if failures >= MAX_CONSECUTIVE_FAILURES else "retrying"),
    }
    if status == "success" and (not current.get("window_end") or window_end >= current["window_end"]):
        new["window_start"], new["window_end"] = window_start, window_end
    connection.execute(
        f"INSERT OR REPLACE INTO source_watermarks({', '.join(WATERMARK_COLUMNS)}) "
        f"VALUES({', '.join(':' + name for name in WATERMARK_COLUMNS)})", new)


def _record(connection, source, status, started, finished, **details):
    _interrupt_stale(connection, source, finished)
    run_id = connection.execute(
        "INSERT INTO source_runs(source, started_at, status) VALUES(?, ?, 'running')", (source, _iso(started))
    ).lastrowid
    _settle(connection, {"id": run_id, "source": source, "started_at": _iso(started)}, status, finished, **details)
    return run_id


def begin(source, now=None, *, db=None):
    """Start a run and return its id. A run left ``running`` by a crashed process becomes ``interrupted``."""
    started = _dt(now)
    with _session(db) as connection, _transaction(connection):
        _interrupt_stale(connection, source, started)
        run_id = connection.execute(
            "INSERT INTO source_runs(source, started_at, status) VALUES(?, ?, 'running')", (source, _iso(started))
        ).lastrowid
        connection.execute(
            "INSERT INTO source_watermarks(source, last_attempt_at, last_status) VALUES(?, ?, 'running') "
            "ON CONFLICT(source) DO UPDATE SET last_attempt_at=excluded.last_attempt_at, last_status='running'",
            (source, _iso(started)))
    return run_id


def finish(source, status, retrieved=None, processed=None, failed_requests=0, window_start=None,
           window_end=None, error=None, checkpoint=None, *, now=None, run_id=None, db=None):
    """Settle the running run of ``source``. Only ``success`` advances the watermark window.

    A checkpoint left unset keeps the previous one unless the run succeeded (success clears it).
    """
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    finished = _dt(now)
    with _session(db) as connection, _transaction(connection):
        run = _first(connection, "SELECT * FROM source_runs WHERE source=? AND status='running' "
                                 "AND (? IS NULL OR id=?) ORDER BY id DESC", (source, run_id, run_id))
        if run is None:
            raise LookupError(f"No running {source} run to finish.")
        _settle(connection, run, status, finished, retrieved, processed, failed_requests,
                window_start, window_end, error, checkpoint)
    return run["id"]


def set_checkpoint(source, checkpoint, *, db=None):
    """Save resumable progress (opaque text) mid-run so an interrupted search can continue."""
    with _session(db) as connection, _transaction(connection):
        connection.execute("UPDATE source_watermarks SET checkpoint=? WHERE source=?", (checkpoint, source))
        connection.execute("UPDATE source_runs SET checkpoint=? WHERE source=? AND status='running'",
                           (checkpoint, source))


def _outcome(item):
    # Not-connected sources and deliberate policy deferrals are not attempts; staleness still flags a source that
    # has not refreshed for too long.
    if item.get("kind") == "family" or item.get("status") in ("not connected", "deferred"):
        return None
    return COVERAGE_STATUS.get(item.get("status"), "failure")


def record_coverage(coverage, started, finished, *, windows=None, db=None):
    """Record one run per source from a ``job_search_agent.scan`` coverage mapping; return {source: status}.

    searched -> success; partial -> partial (recorded, watermark not advanced); failed or unknown -> failure.
    A failure stores no retrieved count so it can never be read as zero jobs. Job-family, "not connected" and
    deliberately deferred entries are not attempts and are skipped. ``windows`` maps source -> (start, end);
    without one a success covers a snapshot taken at ``started``.
    """
    started, finished = _dt(started), _dt(finished)
    recorded = {}
    with _session(db) as connection, _transaction(connection):
        for source, item in coverage.items():
            status = _outcome(item)
            if status is None:
                continue
            issues = [str(issue) for issue in item.get("issues", [])]
            error = None
            if status != "success":
                error = item.get("error") or "; ".join(issues) or f"Source reported {item.get('status')!r}."
                if item.get("status") == "deferred":
                    error = f"Deferred: {error}"
            returned_data = status != "failure"
            matches = int(item.get("matches", 0)) if returned_data else None
            failed_requests = item.get("failed_requests")
            if not isinstance(failed_requests, int):
                failed_requests = 0 if status == "success" else len(issues) if returned_data else 1
            window = (windows or {}).get(source) or (started, started)
            duration = item.get("duration_seconds")
            _record(connection, source, status, started, finished, retrieved=matches,
                    processed=int(item["processed"]) if returned_data and "processed" in item else matches,
                    failed_requests=failed_requests, window_start=window[0], window_end=window[1],
                    error=error, checkpoint=item.get("checkpoint"),
                    duration=duration if isinstance(duration, (int, float)) else False)
            recorded[source] = status
    return recorded


def record_run(source, status, started, finished, *, retrieved=None, processed=None, failed_requests=None,
               window_start=None, window_end=None, error=None, checkpoint=None, db=None):
    """Record a run that already completed (for example a subprocess stage) in a single call."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    with _session(db) as connection, _transaction(connection):
        return _record(connection, source, status, _dt(started), _dt(finished), retrieved=retrieved,
                       processed=processed, failed_requests=failed_requests, window_start=window_start,
                       window_end=window_end, error=error, checkpoint=checkpoint)


def last_reads(sources=None, *, db=None):
    """{source: ISO time it was last actually read}, completely (success) or partly (partial).

    A source that was skipped, interrupted or failed before returning data is not "read", so it stays at the front of
    the queue until a run really reaches it. Sources never read are absent.
    """
    wanted = set(sources) if sources is not None else None
    with _session(db) as connection:
        rows = _fetch(connection, "SELECT source, last_success_at, last_partial_at FROM source_watermarks")
    found = {}
    for row in rows:
        moments = [value for value in (row["last_success_at"], row["last_partial_at"]) if value]
        if moments and (wanted is None or row["source"] in wanted):
            found[row["source"]] = max(moments)
    return found


def run_history(since, *, db=None):
    """Settled source runs started at or after ``since`` (oldest first), for recovery measurements."""
    with _session(db) as connection:
        return _fetch(connection, "SELECT id, source, status, started_at, error FROM source_runs "
                                  "WHERE started_at >= ? AND status != 'running' ORDER BY id", (_iso(_dt(since)),))


def get(source, *, db=None):
    with _session(db) as connection:
        return _first(connection, "SELECT * FROM source_watermarks WHERE source=?", (source,))


def history(source=None, limit=100, *, db=None):
    """Newest-first run history, optionally for one source."""
    with _session(db) as connection:
        return _fetch(connection, "SELECT * FROM source_runs WHERE (? IS NULL OR source=?) ORDER BY id DESC LIMIT ?",
                      (source, source, limit))


def recovery_plan(source, now=None, default_lookback=timedelta(days=7), overlap=timedelta(days=1),
                  max_lookback=timedelta(days=30), *, db=None):
    """Where to resume ``source``: last successful window end minus ``overlap``.

    The start is never later than ``now - default_lookback`` and never earlier than ``now - max_lookback``;
    ``truncated`` is true when the outage was longer than ``max_lookback`` so older coverage cannot be recovered.
    """
    if max_lookback < default_lookback:
        raise ValueError("max_lookback must not be shorter than default_lookback")
    now = _dt(now)
    row = get(source, db=db)
    last_end = _dt(row["window_end"]) if row and row["window_end"] else None
    wanted = now - default_lookback if last_end is None else min(last_end - overlap, now - default_lookback)
    start = max(wanted, now - max_lookback)
    return {"start": start, "end": now, "last_success_end": last_end, "truncated": wanted < start}


def recovery_window(source, now=None, default_lookback=timedelta(days=7), overlap=timedelta(days=1),
                    max_lookback=timedelta(days=30), *, db=None):
    """Start datetime to search ``source`` from; see ``recovery_plan``."""
    return recovery_plan(source, now, default_lookback, overlap, max_lookback, db=db)["start"]


def recovery_windows(sources, now=None, default_lookback=timedelta(days=7), overlap=timedelta(days=1),
                     max_lookback=timedelta(days=30), *, db=None):
    """``recovery_plan`` for each of ``sources``, keyed by name.

    Every source has its own checkpoint, so one source's failure never widens or narrows another's window: a
    source that missed runs resumes from its own last success, while a healthy one resumes from its latest.
    """
    names = list(dict.fromkeys(sources))
    with _session(db) as connection:
        return {name: recovery_plan(name, now, default_lookback, overlap, max_lookback, db=connection)
                for name in names}


def lookback_days(start, now=None):
    """Whole days (at least 1, rounded up) from ``start`` to ``now``, for day-granular source queries."""
    return max(1, math.ceil((_dt(now) - _dt(start)).total_seconds() / 86400))


def _threshold(stale_after, source):
    if isinstance(stale_after, dict):
        return stale_after.get(source, DEFAULT_STALE_AFTER)
    return stale_after


def _freshness(row, now, stale_after):
    threshold = _threshold(stale_after, row["source"])
    success = _dt(row["last_success_at"]) if row["last_success_at"] else None
    partial = _dt(row["last_partial_at"]) if row["last_partial_at"] else None
    age = (now - success).total_seconds() if success else None
    if success and now - success <= threshold:
        state = "fresh"
    elif partial and now - partial <= threshold:
        state = "partial"
    else:
        state = "stale" if success or partial else "never"
    return {"source": row["source"], "state": state, "last_success_at": row["last_success_at"],
            "age_seconds": age, "stale_after_seconds": threshold.total_seconds()}


def freshness(source, now=None, stale_after=DEFAULT_STALE_AFTER, *, db=None):
    """Freshness of one source: fresh, partial (only incomplete data recently), stale, never or unknown."""
    row = get(source, db=db)
    if row is None:
        return {"source": source, "state": "unknown", "last_success_at": None, "age_seconds": None,
                "stale_after_seconds": _threshold(stale_after, source).total_seconds()}
    return _freshness(row, _dt(now), stale_after)


def _table(connection, now, stale_after):
    rows = _fetch(connection, "SELECT * FROM source_watermarks ORDER BY source")
    return [{**row, "freshness": _freshness(row, now, stale_after)} for row in rows]


def source_table(now=None, stale_after=DEFAULT_STALE_AFTER, *, db=None):
    """Every source's current state with its freshness, sorted by name."""
    with _session(db) as connection:
        return _table(connection, _dt(now), stale_after)


def snapshot(now=None, stale_after=DEFAULT_STALE_AFTER, *, db=None):
    """``source_table`` as a {source: row} mapping."""
    return {row["source"]: row for row in source_table(now, stale_after, db=db)}


def stale_sources(now=None, stale_after=DEFAULT_STALE_AFTER, *, db=None):
    """Freshness records of sources with no recent success or partial refresh (stale or never succeeded)."""
    return [row["freshness"] for row in source_table(now, stale_after, db=db)
            if row["freshness"]["state"] in ("stale", "never")]


def carry_forward(previous_jobs, current_jobs, coverage, retrieved_at, key, now=None, max_age=timedelta(days=7)):
    """Earlier jobs of failed or partial sources, so an outage is never read as "those jobs are gone".

    A failed source returned nothing and a partial one returned an incomplete set, so in both cases the earlier
    postings it supplied stay until a complete run replaces them. ``key`` maps a job to its identity (requisition
    key). A job already found this run is not repeated. Jobs older than ``max_age`` since originally retrieved are
    dropped. Returned jobs are copies flagged with ``carried_forward`` (source, original retrieval time, reason and
    the outcome that kept them).
    """
    now = _dt(now)
    failed = {name: item for name, item in coverage.items() if _outcome(item) in ("failure", "partial")}
    current = {key(job) for job in current_jobs}
    carried = []
    for job in previous_jobs:
        parts = str(job.get("source", "")).split("; ")
        name = next((name for name in failed for part in parts
                     if part == name or part.startswith(name + " ")), None)
        if name is None or key(job) in current:
            continue
        retrieved = (job.get("carried_forward") or {}).get("retrieved_at") or retrieved_at
        if not retrieved or now - _dt(retrieved) > max_age:
            continue
        item = failed[name]
        reason = item.get("error") or "; ".join(str(issue) for issue in item.get("issues", [])) or item.get("status")
        carried.append({**job, "carried_forward": {"source": name, "retrieved_at": _iso(retrieved),
                                                    "reason": str(reason)[:300], "outcome": _outcome(item)}})
    return carried


def begin_cycle(now=None, *, db=None):
    """Record the start of a scheduled cycle; a cycle left ``running`` by a crash becomes ``interrupted``."""
    started = _dt(now)
    with _session(db) as connection, _transaction(connection):
        connection.execute(
            "UPDATE cycle_runs SET status='interrupted', finished_at=?, error=? WHERE status='running'",
            (_iso(started), INTERRUPTED))
        return connection.execute("INSERT INTO cycle_runs(started_at, status) VALUES(?, 'running')",
                                  (_iso(started),)).lastrowid


def finish_cycle(cycle_id, status, stages=None, error=None, now=None, *, db=None):
    if status not in ("succeeded", "partial", "failed"):
        raise ValueError("status must be succeeded, partial or failed")
    with _session(db) as connection, _transaction(connection):
        connection.execute(
            "UPDATE cycle_runs SET status=?, finished_at=?, stages=?, error=? WHERE id=?",
            (status, _iso(_dt(now)), json.dumps(stages or [], ensure_ascii=False), error, cycle_id))


def cycles(limit=50, *, db=None):
    """Newest-first cycle history with decoded stage results."""
    with _session(db) as connection:
        rows = _fetch(connection, "SELECT * FROM cycle_runs ORDER BY id DESC LIMIT ?", (limit,))
    return [{**row, "stages": json.loads(row["stages"])} for row in rows]


def expected_slots(start, end, slots=SLOTS, tz=TIMEZONE):
    """UTC instants of local ``slots`` (hours) in ``start < slot <= end``; DST-correct for ``tz``."""
    zone = ZoneInfo(tz)
    start, end = _dt(start), _dt(end)
    day, last = start.astimezone(zone).date(), end.astimezone(zone).date()
    found = []
    while day <= last:
        for hour in sorted(slots):
            slot = datetime(day.year, day.month, day.day, hour, tzinfo=zone).astimezone(timezone.utc)
            if start < slot <= end:
                found.append(slot)
        day += timedelta(days=1)
    return found


def next_run(now=None, slots=SLOTS, tz=TIMEZONE):
    now = _dt(now)
    return expected_slots(now, now + timedelta(days=2), slots, tz)[0]


def _missed(starts, statuses, now, slots, tz, grace, lookback, since):
    since = _dt(since) if since else starts[0] if starts else None
    if since is None:
        return []
    floor = max(now - lookback, since)
    zone = ZoneInfo(tz)
    every = expected_slots(floor - timedelta(days=1), now + timedelta(days=2), slots, tz)
    missed = []
    for slot, following in zip(every, every[1:]):
        if not floor < slot <= now - grace:
            continue
        if any(slot <= started < following for started in starts):
            continue
        later = next(((started, status) for started, status in zip(starts, statuses) if started >= following), None)
        missed.append({
            "slot": _iso(slot), "slot_local": slot.astimezone(zone).isoformat(timespec="minutes"),
            "recovered_by": None if later is None else {"started_at": _iso(later[0]), "status": later[1]},
        })
    return missed


def missed_runs(now=None, slots=SLOTS, tz=TIMEZONE, grace=timedelta(minutes=30), lookback=timedelta(days=7),
                since=None, *, db=None):
    """Scheduled slots in the last ``lookback`` (and after ``since``, default the first recorded cycle) with no cycle.

    A slot counts as executed when a cycle started between it and the next slot. Slots are reported only after
    ``grace`` has passed. ``recovered_by`` is the next cycle that did run, if any.
    """
    now = _dt(now)
    with _session(db) as connection:
        rows = _fetch(connection, "SELECT started_at, status FROM cycle_runs ORDER BY started_at")
    return _missed([_dt(row["started_at"]) for row in rows], [row["status"] for row in rows],
                   now, slots, tz, grace, lookback, since)


def _compact(cycle):
    return {"id": cycle["id"], "started_at": cycle["started_at"], "finished_at": cycle["finished_at"],
            "status": cycle["status"], "error": cycle["error"],
            "stages": [{key: (str(value)[:300] if key == "detail" else value)
                        for key, value in stage.items() if key in ("name", "status", "exit_code", "detail")}
                       for stage in cycle["stages"]]}


def operations_summary(now=None, stale_after=DEFAULT_STALE_AFTER, slots=SLOTS, tz=TIMEZONE,
                       grace=timedelta(minutes=30), *, db=None):
    """JSON-serialisable dashboard data: per-source table, stale sources, missed runs, last cycle, next run."""
    now = _dt(now)
    with _session(db) as connection:
        sources = _table(connection, now, stale_after)
        missed = missed_runs(now, slots, tz, grace, db=connection)
        recent = [_compact(cycle) for cycle in cycles(10, db=connection)]
        history = run_history(now - RECOVERY_WINDOW, db=connection)
    families = source_coverage.build(sources, history, now)
    stale = [row["freshness"] for row in sources if row["freshness"]["state"] in ("stale", "never")]
    failing = [row["source"] for row in sources if row["last_status"] in ("failure", "interrupted")]
    partial = [row["source"] for row in sources if row["last_status"] == "partial"]
    reasons = ([f"{len(stale)} stale source(s)"] if stale else []) + \
              ([f"{len(failing)} source(s) failing"] if failing else []) + \
              source_coverage.attention(families) + \
              ([f"{len(missed)} missed run(s)"] if missed else []) + \
              (["last cycle failed"] if recent and recent[0]["status"] in ("failed", "interrupted") else [])
    following = next_run(now, slots, tz)
    return {
        "generated_at": _iso(now),
        "timezone": tz,
        "schedule_hours": list(slots),
        "next_run": {"at": _iso(following), "local": following.astimezone(ZoneInfo(tz)).isoformat(timespec="minutes")},
        "sources": sources,
        "families": families,
        "stale_sources": stale,
        "failing_sources": failing,
        "partial_sources": partial,
        "missed_runs": missed,
        "last_cycle": recent[0] if recent else None,
        "recent_cycles": recent,
        "needs_attention": bool(reasons),
        "attention_reasons": reasons,
    }
