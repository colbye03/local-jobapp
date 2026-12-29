"""Discovery metrics: what each source, employer and job family produced, and what became of it.

``compute`` turns one run's coverage, duplicate records and screened jobs into counts per source, per employer and
per job family:

* ``retrieved``: postings the source returned before any decision.
* ``rejected``: dropped by discovery triage, with the reason breakdown (``rejected_reasons``).
* ``duplicate``: copies dropped because another source returned the same posting.
* ``evaluated``: unique postings that went on to qualification and fit scoring (the jobs in the report).
* ``previously_applied``: evaluated postings the application ledger confirms were already submitted.
* ``qualified``: evaluated postings that pass the hard screens (location, pay, not already applied for).
* ``recommended``: qualified postings the fit engine rates APPLY or MAYBE at or above the minimum fit.

For employers and job families ``retrieved`` is the evaluated plus duplicate postings, raised to the per-employer
retrieved count where the source reports one; ``rejected`` is only known (not ``None``) for employers a source
reports per posting. The source table is the authoritative place for rejection reasons.

``imbalance`` sets each employer's share of retrieved postings against its share of recommended ones so any skew in
discovery, qualification or fit is visible. Nothing here ranks, filters or scores a posting, and nothing depends on
which employer a posting belongs to.

``record`` stores one run's counts in SQLite (additive tables under their own migration component, replaced when the
same run is re-screened) and ``summary``, ``history`` and ``series`` read them back. Every function tolerates the
minimal coverage entries of older reports.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sqlite3

import candidate_profile
import northstar_db
import source_adapters
import source_status

COMPONENT = "discovery_metrics"
DATABASE = northstar_db.DATABASE
FORMAT_VERSION = 1
DIMENSIONS = ("source", "employer", "family")
COUNTERS = ("retrieved", "rejected", "duplicate", "evaluated", "previously_applied", "qualified", "recommended")
QUALIFIED_LANES = ("shortlist", "needs_review")
RECOMMENDED = ("APPLY", "MAYBE")
RETAINED_RUNS = 400          # runs kept in SQLite; older ones are pruned
MAX_EMPLOYER_ROWS = 200      # employer rows kept per run; the rest are summed into one "Other employers" row
IMBALANCE_ROWS = 25          # employers listed in the imbalance view
IMBALANCE_POINTS = 10.0      # a share gap this wide (percentage points) is flagged...
IMBALANCE_MIN_RETRIEVED = 5  # ...for employers with at least this many retrieved postings, to avoid small-number noise
OTHER_EMPLOYERS = "Other employers"
UNCLASSIFIED = "Unclassified"
SOURCE_FILTER = "source title filter"
NOTICE = ("Shares compare each employer's portion of retrieved postings with its portion of recommended ones. A wide "
          "gap shows where discovery, qualification or fit is shaping the results; it is not a judgement of the "
          "employer.")

MIGRATIONS = ["""
CREATE TABLE discovery_runs(
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL UNIQUE,
    completed_at TEXT NOT NULL,
    min_fit INTEGER NOT NULL,
    totals TEXT NOT NULL,
    duplicates TEXT NOT NULL
);
CREATE TABLE discovery_counts(
    run_id INTEGER NOT NULL REFERENCES discovery_runs(id) ON DELETE CASCADE,
    dimension TEXT NOT NULL CHECK(dimension IN ('source', 'employer', 'family')),
    name TEXT NOT NULL,
    access TEXT,
    status TEXT,
    retrieved INTEGER NOT NULL DEFAULT 0,
    rejected INTEGER,
    duplicate INTEGER NOT NULL DEFAULT 0,
    evaluated INTEGER NOT NULL DEFAULT 0,
    previously_applied INTEGER NOT NULL DEFAULT 0,
    qualified INTEGER NOT NULL DEFAULT 0,
    recommended INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(run_id, dimension, name)
);
CREATE INDEX discovery_counts_by_name ON discovery_counts(dimension, name, run_id);
"""]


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


def _whole(value, default=0):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else default


def _key(name):
    return " ".join(str(name or "").casefold().split())


def _blank(**extra):
    row = {name: 0 for name in COUNTERS}
    row.update(extra)
    return row


def _unreported():
    """A source a job names that has no coverage entry (for example one that was carried in from alerts)."""
    return _blank(access=None, access_label="Not reported", status="unknown", capped=0, triaged=None,
                  rejected_reasons={})


def _reasons(entry):
    """Rejection reasons for one coverage entry: the adapter's own breakdown plus any source-side filter counts."""
    given = entry.get("rejected")
    reasons = ({str(reason)[:60]: _whole(count) for reason, count in given.items() if _whole(count)}
               if isinstance(given, dict) else {})
    title = sum(reasons.get(reason, 0) for reason in (source_adapters.REJECT_TITLE, source_adapters.REJECT_RELEVANCE))
    extra = _whole(entry.get("filtered_title")) - title
    if extra > 0:
        reasons[SOURCE_FILTER] = reasons.get(SOURCE_FILTER, 0) + extra
    extra = _whole(entry.get("filtered_location")) - reasons.get(source_adapters.REJECT_LOCATION, 0)
    if extra > 0:
        reasons[source_adapters.REJECT_LOCATION] = reasons.get(source_adapters.REJECT_LOCATION, 0) + extra
    return reasons


def _owners(source, names):
    """Coverage names a job's source string belongs to; a part that matches none keeps its own label."""
    parts = source if isinstance(source, (list, tuple)) else str(source or "").split("; ")
    owners = []
    for part in parts:
        part = str(part).strip()
        if not part:
            continue
        owner = next((name for name in names if part == name or part.startswith(name + " ")), part)
        if owner not in owners:
            owners.append(owner)
    return owners


def duplicate_summary(records, names=()):
    """Count duplicate records by the source, employer and family of the copy that was dropped."""
    summary = {"total": 0, "by_source": {}, "by_employer": {}, "by_family": {}}
    for record in records or []:
        if not isinstance(record, dict):
            continue
        summary["total"] += 1
        if record.get("company"):
            company = str(record["company"])
            summary["by_employer"][company] = summary["by_employer"].get(company, 0) + 1
        for family in record.get("families") or []:
            summary["by_family"][str(family)] = summary["by_family"].get(str(family), 0) + 1
        for owner in _owners(record.get("dropped_source"), names):
            summary["by_source"][owner] = summary["by_source"].get(owner, 0) + 1
    return summary


def job_outcome(job, floor=None):
    """``(previously_applied, qualified, recommended)`` for one screened job."""
    floor = candidate_profile.DEFAULT_MIN_FIT if floor is None else floor
    previously_applied = job.get("application_status") == "confirmed"
    lane = (job.get("validation") or {}).get("lane")
    qualified = lane in QUALIFIED_LANES and not previously_applied
    fit = job.get("fit") if isinstance(job.get("fit"), dict) else {}
    total = fit.get("total")
    threshold = (fit.get("thresholds") or {}).get("min_fit")
    threshold = threshold if isinstance(threshold, int) and not isinstance(threshold, bool) else floor
    recommended = (qualified and isinstance(total, (int, float)) and total >= threshold
                   and fit.get("recommendation") in RECOMMENDED)
    return previously_applied, qualified, bool(recommended)


def _families(job):
    labels = []
    for family in list(job.get("job_families") or []) + list((job.get("discovery") or {}).get("families") or []):
        if family and str(family) not in labels:
            labels.append(str(family))
    return labels or [UNCLASSIFIED]


def _source_rows(coverage):
    rows = {}
    for name, entry in (coverage or {}).items():
        if not isinstance(entry, dict) or entry.get("kind") == "family":
            continue
        reasons = _reasons(entry)
        retrieved = _whole(entry.get("retrieved"), None)
        retrieved = _whole(entry.get("matches")) if retrieved is None else retrieved
        access = source_status.classify(entry)
        rows[name] = _blank(retrieved=retrieved, rejected=sum(reasons.values()), access=access,
                            access_label=source_status.LABELS[access], status=str(entry.get("status") or "unknown"),
                            capped=_whole(entry.get("capped")), triaged=_whole(entry.get("evaluated"), None),
                            rejected_reasons=reasons)
    return rows


def imbalance(employers):
    """Each employer's share of retrieved versus recommended postings, largest sources of postings first."""
    total_retrieved = sum(row["retrieved"] for row in employers.values())
    total_recommended = sum(row["recommended"] for row in employers.values())
    rows = []
    for name, row in employers.items():
        retrieved_share = 100.0 * row["retrieved"] / total_retrieved if total_retrieved else 0.0
        recommended_share = 100.0 * row["recommended"] / total_recommended if total_recommended else 0.0
        gap = recommended_share - retrieved_share
        flagged = (total_recommended > 0 and row["retrieved"] >= IMBALANCE_MIN_RETRIEVED
                   and abs(gap) >= IMBALANCE_POINTS)
        flag = ""
        if flagged:
            flag = "over-represented in recommendations" if gap > 0 else "under-represented in recommendations"
        rows.append({"employer": name, "retrieved": row["retrieved"], "recommended": row["recommended"],
                     "retrieved_share": round(retrieved_share, 1), "recommended_share": round(recommended_share, 1),
                     "gap": round(gap, 1), "flag": flag})
    rows.sort(key=lambda item: (-item["retrieved"], -item["recommended"], item["employer"].casefold()))
    return {"rows": rows[:IMBALANCE_ROWS], "employers": len(rows), "retrieved": total_retrieved,
            "recommended": total_recommended, "flagged": sum(bool(item["flag"]) for item in rows),
            "points_threshold": IMBALANCE_POINTS, "notice": NOTICE}


def _fold_employers(rows):
    ranked = sorted(rows.items(), key=lambda item: (-item[1]["retrieved"], -item[1]["recommended"],
                                                    item[0].casefold()))
    kept, rest = dict(ranked[:MAX_EMPLOYER_ROWS]), ranked[MAX_EMPLOYER_ROWS:]
    if rest:
        other = _blank(employers=len(rest), rejected=0)
        for _, row in rest:
            for counter in COUNTERS:
                if counter == "rejected" and row[counter] is None:
                    continue
                other[counter] += row[counter]
        kept[OTHER_EMPLOYERS] = other
    return kept


def _floor(jobs, given):
    """The minimum fit the run was scored against: the caller's, else the jobs' own, else the profile default."""
    if _whole(given, None) is not None:
        return given
    for job in jobs or []:
        value = (((job or {}).get("fit") or {}).get("thresholds") or {}).get("min_fit")
        if _whole(value, None) is not None:
            return value
    return candidate_profile.DEFAULT_MIN_FIT


def compute(jobs, coverage, duplicates=None, *, min_fit=None):
    """Counts per source, employer and family for one run.

    ``jobs`` are the run's screened jobs, ``coverage`` the scan's coverage mapping and ``duplicates`` the
    de-duplication records (or the ``duplicates`` block of an earlier result, so a re-screen keeps the same counts).
    Jobs carried forward from an earlier run were not retrieved now; they are tallied apart and not counted.
    A posting found by several sources is credited to each of them; the totals count it once.
    """
    floor = _floor(jobs, min_fit)
    sources = _source_rows(coverage)
    names = list(sources)
    if isinstance(duplicates, dict) and "total" in duplicates:
        duplicate = {key: dict(duplicates.get(key) or {}) for key in ("by_source", "by_employer", "by_family")}
        duplicate["total"] = _whole(duplicates["total"])
    else:
        duplicate = duplicate_summary(duplicates, names)
    display, reported = {}, {}
    for entry in (coverage or {}).values():
        if isinstance(entry, dict) and entry.get("kind") != "family" and isinstance(entry.get("employers"), dict):
            for employer, count in entry["employers"].items():
                label = display.setdefault(_key(employer), str(employer))
                reported[label] = reported.get(label, 0) + _whole(count)
    employers, families = {}, {}
    totals = _blank(jobs=0, carried_forward=0)
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        if job.get("carried_forward"):
            totals["carried_forward"] += 1
            continue
        previously_applied, qualified, recommended = job_outcome(job, floor)
        company = str(job.get("company") or "Unknown employer")
        label = display.setdefault(_key(company), company)
        targets = [employers.setdefault(label, _blank())]
        targets += [families.setdefault(family, _blank()) for family in _families(job)]
        owners = _owners(job.get("discovery_sources") or job.get("source"), names)
        for owner in owners:
            targets.append(sources.setdefault(owner, _unreported()))
        if qualified and len(owners) == 1:
            sole = sources[owners[0]]
            sole["only_here"] = sole.get("only_here", 0) + 1
        for target in targets:
            target["evaluated"] += 1
        for target in targets + [totals]:
            target["previously_applied"] += previously_applied
            target["qualified"] += qualified
            target["recommended"] += recommended
        totals["jobs"] += 1
        totals["evaluated"] += 1
    for name, count in duplicate.get("by_source", {}).items():
        sources.setdefault(name, _unreported())["duplicate"] = count
    for row in sources.values():
        row.setdefault("only_here", 0)
        if row["access"] is None:
            row["retrieved"] = row["evaluated"] + row["duplicate"]
    for name, count in duplicate.get("by_employer", {}).items():
        label = display.setdefault(_key(name), name)
        employers.setdefault(label, _blank())["duplicate"] += count
    for name, count in duplicate.get("by_family", {}).items():
        families.setdefault(name, _blank())["duplicate"] = count
    for label, row in employers.items():
        known = row["evaluated"] + row["duplicate"]
        row["retrieved"] = max(reported.get(label, 0), known)
        row["rejected"] = row["retrieved"] - known if label in reported else None
    for label, count in reported.items():
        if label not in employers:
            employers[label] = _blank(retrieved=count, rejected=count)
    for row in families.values():
        row["retrieved"] = row["evaluated"] + row["duplicate"]
        row["rejected"] = None
    totals["retrieved"] = sum(row["retrieved"] for row in sources.values())
    totals["rejected"] = sum(row["rejected"] or 0 for row in sources.values())
    totals["duplicate"] = _whole(duplicate.get("total"))
    gap = imbalance(employers)
    return {"format_version": FORMAT_VERSION, "min_fit": floor, "totals": totals, "sources": sources,
            "employers": _fold_employers(employers), "families": families, "duplicates": duplicate,
            "imbalance": gap}


def _stamp(value):
    """A UTC ISO timestamp, so runs sort chronologically whatever offset the caller used."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _detail(row):
    return {key: value for key, value in row.items() if key not in COUNTERS and key not in ("access", "status")}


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


def record(metrics, started_at, completed_at, *, db=None):
    """Store one run's metrics, replacing any earlier entry for the same run, and return its id."""
    started, completed = _stamp(started_at), _stamp(completed_at)
    with _session(db) as connection, _transaction(connection):
        connection.execute("DELETE FROM discovery_counts WHERE run_id IN "
                           "(SELECT id FROM discovery_runs WHERE started_at = ?)", (started,))
        connection.execute("DELETE FROM discovery_runs WHERE started_at = ?", (started,))
        run_id = connection.execute(
            "INSERT INTO discovery_runs(started_at, completed_at, min_fit, totals, duplicates) VALUES(?, ?, ?, ?, ?)",
            (started, completed, metrics["min_fit"], json.dumps(metrics["totals"]),
             json.dumps(metrics.get("duplicates") or {}))).lastrowid
        rows = [(run_id, dimension, name, row.get("access"), row.get("status"),
                 *(row[counter] for counter in COUNTERS), json.dumps(_detail(row)))
                for dimension, key in (("source", "sources"), ("employer", "employers"), ("family", "families"))
                for name, row in (metrics.get(key) or {}).items()]
        connection.executemany(
            "INSERT INTO discovery_counts(run_id, dimension, name, access, status, " + ", ".join(COUNTERS)
            + ", detail) VALUES(?, ?, ?, ?, ?, " + ", ".join("?" * len(COUNTERS)) + ", ?)", rows)
        for (old,) in connection.execute("SELECT id FROM discovery_runs ORDER BY started_at DESC "
                                         "LIMIT -1 OFFSET ?", (RETAINED_RUNS,)).fetchall():
            connection.execute("DELETE FROM discovery_counts WHERE run_id = ?", (old,))
            connection.execute("DELETE FROM discovery_runs WHERE id = ?", (old,))
    return run_id


def _fetch(connection, sql, params=()):
    cursor = connection.execute(sql, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _run_metrics(connection, run):
    metrics = {"started_at": run["started_at"], "completed_at": run["completed_at"], "min_fit": run["min_fit"],
               "totals": json.loads(run["totals"]), "duplicates": json.loads(run["duplicates"]),
               "sources": {}, "employers": {}, "families": {}, "format_version": FORMAT_VERSION}
    keys = {"source": "sources", "employer": "employers", "family": "families"}
    for row in _fetch(connection, "SELECT * FROM discovery_counts WHERE run_id = ? ORDER BY retrieved DESC, name",
                      (run["id"],)):
        entry = {counter: row[counter] for counter in COUNTERS}
        entry.update(json.loads(row["detail"]))
        if row["dimension"] == "source":
            entry.update(access=row["access"], status=row["status"])
        metrics[keys[row["dimension"]]][row["name"]] = entry
    metrics["imbalance"] = imbalance(metrics["employers"])
    return metrics


def summary(*, db=None):
    """The latest stored run's metrics, with the previous run's totals for comparison; ``None`` before any run."""
    with _session(db) as connection:
        runs = _fetch(connection, "SELECT * FROM discovery_runs ORDER BY started_at DESC LIMIT 2")
        if not runs:
            return None
        metrics = _run_metrics(connection, runs[0])
        metrics["previous"] = ({"started_at": runs[1]["started_at"], "totals": json.loads(runs[1]["totals"])}
                               if len(runs) > 1 else None)
        return metrics


def previous(started_at, *, db=None):
    """Totals of the run stored just before ``started_at`` (a timestamp string), or ``None``."""
    with _session(db) as connection:
        rows = _fetch(connection, "SELECT started_at, totals FROM discovery_runs WHERE started_at < ? "
                                  "ORDER BY started_at DESC LIMIT 1", (_stamp(started_at),))
        return {"started_at": rows[0]["started_at"], "totals": json.loads(rows[0]["totals"])} if rows else None


def history(limit=30, *, db=None):
    """Run totals, newest first."""
    with _session(db) as connection:
        rows = _fetch(connection, "SELECT started_at, completed_at, min_fit, totals FROM discovery_runs "
                                  "ORDER BY started_at DESC LIMIT ?", (max(1, int(limit)),))
        return [{**{key: row[key] for key in ("started_at", "completed_at", "min_fit")},
                 "totals": json.loads(row["totals"])} for row in rows]


def run_health(limit=12, *, db=None):
    """Newest runs' totals with how many sources were read completely, partly or not at all."""
    with _session(db) as connection:
        runs = _fetch(connection, "SELECT id, started_at, completed_at, totals FROM discovery_runs "
                                  "ORDER BY started_at DESC LIMIT ?", (max(1, int(limit)),))
        result = []
        for run in runs:
            counts = dict(_fetch_pairs(connection, "SELECT status, COUNT(*) FROM discovery_counts "
                                                   "WHERE run_id = ? AND dimension = 'source' GROUP BY status",
                                       (run["id"],)))
            result.append({"started_at": run["started_at"], "completed_at": run["completed_at"],
                           "totals": json.loads(run["totals"]), "sources": counts})
        return result


def _fetch_pairs(connection, sql, params=()):
    return connection.execute(sql, params).fetchall()


def series(dimension, name, limit=30, *, db=None):
    """One source, employer or job family's counts across runs, newest first."""
    if dimension not in DIMENSIONS:
        raise ValueError(f"dimension must be one of {', '.join(DIMENSIONS)}")
    with _session(db) as connection:
        rows = _fetch(connection,
                      "SELECT r.started_at AS started_at, c.* FROM discovery_counts c "
                      "JOIN discovery_runs r ON r.id = c.run_id WHERE c.dimension = ? AND c.name = ? "
                      "ORDER BY r.started_at DESC LIMIT ?", (dimension, name, max(1, int(limit))))
        return [{"started_at": row["started_at"], **{counter: row[counter] for counter in COUNTERS}}
                for row in rows]
